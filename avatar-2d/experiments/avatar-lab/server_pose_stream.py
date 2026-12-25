"""Bounded rolling Audio2Mouth windows for the offline synthetic server only."""
import asyncio
from dataclasses import replace
import math

from local_media import ClientMedia, LITE
from media_session import ServerMediaRoutes
from render_backend import RenderRegistry
from server_pose import PALETTE, PoseServer, SAMPLES, SPEC


# Each offset is on both the 30 Hz inference clock and the 50 Hz media clock.
# Emit 1.2 s at a time. The first prediction sees 800 ms more lookahead
# to leave time to compute the second while the first is playing.
BLOCK = SPEC.sample_rate * 12 // 10
LEFT = 2 * BLOCK
RIGHT = BLOCK
FOLLOWING = SPEC.sample_rate * 4 // 10
LIMIT = 2 * BLOCK
STREAM = replace(SPEC, backend="pose-stream-preview")


class StreamingPoseServer(PoseServer):
    """Consume a consecutive prefix while keeping both tracks on the same tick.

    ClientMedia owns the bounded mono input until the final audio read. A single
    inference job per generation projects at most two blocks ahead. The final
    sample count, not the aligned inference padding, ends the reply.
    """
    capabilities = STREAM

    def __init__(self, request, predictor, incarnation):
        super().__init__(request, predictor, incarnation)
        self._prepared = 0
        self._shapes = []
        self._last_window = None
        self.stats.update(windows=0, reused=0, starved_ticks=0, peak_ahead=0, early_starts=0)

    def prepare(self):
        raise RuntimeError("Server renders accepted input directly")

    def queue_depth(self):
        return (len(self._pcm) // 2 - self._offset + SAMPLES - 1) // SAMPLES

    def enqueue(self, wave, metadata, *, start, end, generation):
        if (self.error or self._stopped or type(generation) is not int
                or type(start) is not bool or type(end) is not bool
                or type(metadata.get("generation", generation)) is not int
                or metadata.get("generation", generation) != generation
                or start and sum(not job.done() for job in self._jobs) >= 4):
            return False
        if not ClientMedia.enqueue(self, wave, metadata, start=start, end=end, generation=generation):
            return False
        self._schedule()
        return True

    def _window(self):
        total = len(self._pcm) // 2
        first = self._prepared
        lookahead = FOLLOWING if first else RIGHT
        if first >= total or (not self._ended and total - first < BLOCK + lookahead):
            return None
        last = min(first + BLOCK, total)
        if last - self._offset > LIMIT:
            return None
        return max(first - LEFT, 0), first, last, min(last + lookahead, total)

    def _schedule(self):
        if self._preparing is None and self._window() is not None:
            task = asyncio.create_task(self._fill(self.generation))
            self._preparing = task
            self._jobs.add(task)
            task.add_done_callback(self._jobs.discard)

    async def _fill(self, generation):
        try:
            while generation == self.generation and not self._stopped:
                window = self._window()
                if window is None:
                    return
                lo, first, last, hi = window
                # The input is append-only within a generation. Short tails can need
                # two different spans of the same prediction. Cache only their two
                # derived coefficients, scoped to this instance and this reply.
                if self._last_window and self._last_window[:2] == (lo, hi):
                    shapes = self._last_window[2]
                    self.stats["reused"] += 1
                else:
                    raw = bytes(self._pcm[2*lo:2*hi])
                    result = await self.predictor.predict(raw)
                    if generation != self.generation or self._stopped:
                        self.stats["dropped"] += 1
                        return
                    rows = result["frames"]
                    if (len(rows) != math.ceil((hi-lo) * LITE.fps / SPEC.sample_rate)
                            or any(len(row) != 32 or not all(map(math.isfinite, row)) for row in rows)):
                        raise ValueError("Invalid streaming mouth coefficients")
                    shapes = [(min(1., math.hypot(row[24], row[25])),
                               min(1., math.hypot(row[14], row[15]))) for row in rows]
                self._last_window = (lo, hi, shapes) if last <= LEFT else None
                skip = (first-lo) * LITE.fps // SPEC.sample_rate
                count = math.ceil((last-first) * LITE.fps / SPEC.sample_rate)
                if (len(self._shapes) != first * LITE.fps // SPEC.sample_rate
                        or skip + count > len(shapes)):
                    raise ValueError("Non-contiguous projection")
                self._shapes.extend(shapes[skip:skip+count])
                self._prepared = last
                self.stats["video_frames"] += count
                self.stats["windows"] += 1
                self.stats["peak_ahead"] = max(self.stats["peak_ahead"], last - self._offset)
                if self._ended and last == len(self._pcm) // 2:
                    self.stats["committed"] += 1
        except asyncio.CancelledError:
            if generation == self.generation and not self._stopped:
                self._fault("prediction_cancelled")
            raise
        except Exception as exc:
            if generation == self.generation and not self._stopped:
                self._fault(type(exc).__name__)
        finally:
            if self._preparing is asyncio.current_task():
                self._preparing = None

    def _make_pair(self):
        first = self._offset
        if first >= self._prepared:
            if first and self._reply:
                self.stats["starved_ticks"] += 1
            return bytes(2*SAMPLES), (0., 0.), None
        last = min(first + SAMPLES, self._prepared)
        index = first * LITE.fps // SPEC.sample_rate
        pcm = bytes(self._pcm[2*first:2*last]).ljust(2*SAMPLES, b"\0")
        notice = dict(id=self._reply, generation=self.generation,
                      status="start" if not first else "progress",
                      end=self._ended and last * 2 == len(self._pcm), played_ms=last / 16)
        return pcm, self._shapes[index], (last, notice)

    def _commit_audio(self, last, end):
        if not self._offset and not self._ended:
            self.stats["early_starts"] += 1
        super()._commit_audio(last, end)
        if end:
            self._pcm.clear()
            self._ended = False
            self._reply = None
            self._reset_projection()
        else:
            self._schedule()

    def _reset_projection(self):
        self._shapes.clear()
        self._last_window = None
        self._prepared = self._offset = 0

    def cancel(self):
        self._reset_projection()
        super().cancel()


def stream_routes(predictor):
    registry = RenderRegistry()
    incarnation = 0

    async def allocate(request):
        nonlocal incarnation
        incarnation += 1
        return StreamingPoseServer(request, predictor, incarnation)

    registry.register(STREAM, allocate)
    return ServerMediaRoutes(registry, {name: STREAM.backend for name in PALETTE})
