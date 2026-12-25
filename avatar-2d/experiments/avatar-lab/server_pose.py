"""Offline server pose adapter for two synthetic roles. No gallery or provider."""
import asyncio
from fractions import Fraction
import math
from types import SimpleNamespace

import numpy as np
from aiortc import AudioStreamTrack, VideoStreamTrack
from aiortc.mediastreams import MediaStreamError
from av import AudioFrame, VideoFrame

from local_media import ClientMedia, LITE, Owner
from media_session import ServerMediaRoutes
from render_backend import Delivery, RenderCapabilities, RenderRegistry

SPEC = RenderCapabilities("pose-preview", Delivery.SERVER, 50, 16000, True, "session", True)
PALETTE = {"studio-amber": (211, 110, 43), "studio-blue": (39, 114, 205)}
SAMPLES = SPEC.sample_rate // SPEC.fps


def draw(role, aperture, smile):
    """A small synthetic face with a high-contrast mouth for decoded-frame checks."""
    y, x = np.ogrid[:256, :192]
    image = np.empty((256, 192, 3), np.uint8)
    image[:] = PALETTE[role]
    image[((x-96)/78)**2 + ((y-121)/98)**2 < 1] = (249, 231, 186)
    for cx in (65, 127):
        image[(x-cx)**2 + (y-100)**2 < 9**2] = (47, 41, 58)
        image[(x-cx+2)**2 + (y-98)**2 < 3**2] = 255
    width, height = 27 + 7 * smile, 2 + 22 * aperture
    image[((x-96)/width)**2 + ((y-161)/height)**2 <= 1] = (55, 24, 46)
    return image


class VoiceTrack(AudioStreamTrack):
    def __init__(self, media):
        super().__init__()
        self.media = media

    async def recv(self):
        index, pcm, _ = await self.media.read("audio")
        frame = AudioFrame(format="s16", layout="mono", samples=SAMPLES)
        frame.planes[0].update(pcm)
        frame.sample_rate = SPEC.sample_rate
        frame.pts = index * SAMPLES
        frame.time_base = Fraction(1, SPEC.sample_rate)
        return frame


class FaceTrack(VideoStreamTrack):
    def __init__(self, media):
        super().__init__()
        self.media = media

    async def recv(self):
        index, _, shape = await self.media.read("video")
        pixels = draw(self.media.owner.role, *shape)
        frame = VideoFrame.from_ndarray(pixels, format="rgb24")
        frame.pts = index
        frame.time_base = Fraction(1, SPEC.fps)
        return frame


class PoseServer(ClientMedia):
    """Batch input only. Hold at most one paired 20 ms output interval.

    A slow reader can delay the pair, but never evict unplayed PCM. The output
    clock continues across barge-in. Generation changes invalidate both halves.
    """
    capabilities = SPEC
    reader_timeout = 3.

    def __init__(self, request, predictor, incarnation):
        if request.avatar not in PALETTE:
            raise ValueError("unregistered fixture")
        super().__init__(Owner(request.avatar, request.session, incarnation), predictor)
        self.notify = request.notify
        self.tracks = SimpleNamespace(audio=VoiceTrack(self), video=FaceTrack(self))
        self._preparing = None
        self._jobs = set()
        self._clip = None
        self._offset = self._ticks = 0
        self._next = None
        self._pair = None
        self._read = set()
        self._advance = asyncio.Event()
        self.stats.update(sent_samples=0, committed=0, faults=0)

    def can_request_motion(self):
        return False

    def request_motion(self, name):
        return False

    def idle(self):
        return (not self.error and self._clip is None and self._preparing is None
                and super().idle())

    def queue_depth(self):
        if self._clip is None:
            return super().queue_depth()
        remaining = len(self._clip[0]) // 2 - self._offset
        return (remaining + SAMPLES - 1) // SAMPLES

    def enqueue(self, wave, metadata, *, start, end, generation):
        if (self._clip is not None or self._preparing is not None or self.error
                or len(self._jobs) >= 4 or type(generation) is not int
                or metadata.get("generation", generation) != generation):
            return False
        if not super().enqueue(wave, metadata, start=start, end=end, generation=generation):
            return False
        if end:
            self._preparing = asyncio.create_task(
                self._project(bytes(self._pcm), self._reply, generation))
            self._jobs.add(self._preparing)
            self._preparing.add_done_callback(self._jobs.discard)
        return True

    async def _project(self, pcm, reply, generation):
        try:
            if generation != self.generation or self._stopped:
                return
            prepared = await super().prepare()
            if prepared is None or generation != self.generation or self._stopped:
                return
            shapes = []
            for i in range(prepared["frames"]):
                frame = self.take(self.owner, generation)
                if frame is None or frame.reply != reply or frame.sample != LITE.sample_at(i):
                    raise ValueError("incorrect pose identity or time")
                row = frame.shape
                shapes.append((min(1., math.hypot(row[24], row[25])),
                               min(1., math.hypot(row[14], row[15]))))
            self._clip = (pcm, shapes, reply, generation)
            self._offset = 0
            self.stats["committed"] += 1
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # ClientMedia also cancels on malformed worker output.
            if self._preparing is asyncio.current_task() or self.error:
                self._fault(type(error).__name__)
        finally:
            if self._preparing is asyncio.current_task():
                self._preparing = None

    def _fault(self, reason):
        self.stats["faults"] += 1
        if not self.error:
            self.cancel()
            self.error = reason
        self._advance.set()

    def _make_pair(self):
        if self._clip is None:
            return bytes(2*SAMPLES), (0., 0.), None
        raw, shapes, reply, gen = self._clip
        first = self._offset
        last = min(first + SAMPLES, len(raw)//2)
        pose = min(len(shapes)-1, first * LITE.fps // SPEC.sample_rate)
        packet = raw[first*2:last*2].ljust(2*SAMPLES, b"\0")
        info = dict(id=reply, generation=gen, status="start" if first == 0 else "progress",
                    end=last*2 == len(raw), played_ms=last / 16)
        return packet, shapes[pose], (last, info)

    async def read(self, kind):
        if kind not in ("audio", "video"):
            raise ValueError("invalid track")
        while True:
            if self._stopped or self.error:
                raise MediaStreamError
            if kind in self._read:
                try:
                    await asyncio.wait_for(self._advance.wait(), self.reader_timeout)
                except asyncio.TimeoutError:
                    self._fault("unpaired_track")
                    raise MediaStreamError from None
                continue
            if self._pair is None:
                loop = asyncio.get_running_loop()
                if self._next is not None and loop.time() < self._next:
                    await asyncio.sleep(self._next - loop.time())
                    continue
                self._pair = self._make_pair()
                now = loop.time()
                if self._next is None or now - self._next >= 1/SPEC.fps:
                    self._next = now
                self._next += 1/SPEC.fps
            pcm, shape, commit = self._pair
            index = self._ticks
            self._read.add(kind)
            if kind == "audio" and commit is not None:
                last, notice = commit
                self._commit_audio(last, notice["end"])
                try:
                    self.notify(dict(notice))
                except Exception:
                    self._fault("notify")
                    raise MediaStreamError from None
            if len(self._read) == 2:
                self._rotate()
            return index, pcm, shape

    def _commit_audio(self, last, end):
        self.stats["sent_samples"] += last - self._offset
        self._offset = last
        if end:
            self._clip = None

    def _rotate(self):
        self._ticks += 1
        self._pair = None
        self._read.clear()
        self._advance.set()
        self._advance = asyncio.Event()

    def cancel(self):
        if self._stopped:
            return
        super().cancel()
        self._clip = None
        if self._pair is not None:
            # Preserve both RTP clocks if only one track has read the old tick.
            self._pair = self._make_pair()
        if self._preparing:
            if self._preparing is not asyncio.current_task():
                self._preparing.cancel()
            self._preparing = None

    async def stop(self):
        if self._stopped:
            return True
        jobs = tuple(self._jobs)
        await super().stop()
        self._advance.set()
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)
        self.tracks.audio.stop()
        self.tracks.video.stop()
        return True

    def release(self):
        if any(not task.done() for task in self._jobs) or not super().release():
            return False
        self.notify = None
        return True


def routes(predictor):
    registry = RenderRegistry()
    incarnation = 0

    async def allocate(request):
        nonlocal incarnation
        incarnation += 1
        return PoseServer(request, predictor, incarnation)

    registry.register(SPEC, allocate)
    return ServerMediaRoutes(registry, {name: SPEC.backend for name in PALETTE})
