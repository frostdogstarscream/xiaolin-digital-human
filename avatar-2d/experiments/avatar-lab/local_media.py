"""Local 2D playback. The worker returns poses, never a provider or a track."""
import asyncio
from collections import deque
from dataclasses import dataclass
import json
import math
from pathlib import Path
import subprocess
import sys

import numpy as np

GATEWAY = Path(__file__).resolve().parent.parent / "qwen-realtime-v2"
sys.path.insert(0, str(GATEWAY))
from render_backend import Delivery, RenderCapabilities, RenderRegistry

LITE = RenderCapabilities("liteavatar-poses", Delivery.LOCAL, 30, 16000, True,
                          "client", True, actions=True)
MAX_SAMPLES = 30 * LITE.sample_rate


class PoseWorker:
    """Cancel queued work, but drain every request written to the shared pipe."""
    def __init__(self):
        self.process = None
        self.lock = asyncio.Lock()
        self.info = {}
        self.closed = False
        self.readers = set()
        self.sent = 0

    @classmethod
    async def start(cls, root, *, cpu_threads=2, limit_ort=False):
        if type(limit_ort) is not bool or (limit_ort and cpu_threads != 2):
            raise ValueError("Isolate the ONNX trial from the torch thread trial")
        if type(cpu_threads) is not int or cpu_threads not in (2, 4):
            raise ValueError("Choose a registered CPU thread count")
        lab = Path(__file__).resolve().parent
        folder = Path(root).resolve(strict=True) / "lite-avatar"
        binary = folder / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        vendor = folder / "vendor/lite-avatar"
        worker = cls()
        worker.process = await asyncio.create_subprocess_exec(
            str(binary), "-B", "-X", "utf8", str(lab / "lite_pose_worker.py"), str(vendor),
            str(cpu_threads), *(["ort4"] if limit_ort else []),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=1024*1024,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            info = await worker._read(120)
            if (not info.get("ready") or info["fps"] != LITE.fps
                    or info["device"] != "CPUExecutionProvider" or info.get("threads") != cpu_threads
                    or (limit_ort and info.get("ort_threads") != 4)):
                raise RuntimeError("Unexpected worker capabilities")
            worker.info = info
            return worker
        except BaseException:
            await worker.close()
            raise

    async def _read(self, timeout):
        data = await asyncio.wait_for(self.process.stdout.readline(), timeout)
        if not data:
            raise RuntimeError("LiteAvatar offline worker stopped")
        return json.loads(data)

    async def predict(self, raw):
        if not raw or len(raw) % 2 or len(raw) > MAX_SAMPLES * 2:
            raise ValueError("Expected 1 to 480000 mono PCM16 samples")
        if self.closed or len(self.readers) >= 4:
            raise RuntimeError("Pose worker unavailable")
        # The lock protects both halves of the pipe. Dropping a queued task
        # saves its slot. Dropping an in-flight reader would poison the next turn.
        started = asyncio.Event()
        reader = asyncio.create_task(self._exchange(raw, started))
        self.readers.add(reader)
        def finished(task):
            self.readers.discard(task)
            if not task.cancelled():
                task.exception()
        reader.add_done_callback(finished)
        try:
            return await asyncio.shield(reader)
        except asyncio.CancelledError:
            if not started.is_set():
                reader.cancel()
                self.readers.discard(reader)
            raise

    async def _exchange(self, raw, started):
        async with self.lock:
            if self.closed:
                raise RuntimeError("Closed worker")
            try:
                started.set()  # No await between marking ownership and writing.
                self.process.stdin.write((len(raw)//2).to_bytes(4, "big") + raw)
                await self.process.stdin.drain()
                self.sent += 1
                response = await self._read(60)
                count = math.ceil(len(raw) * LITE.fps / (2 * LITE.sample_rate))
                if (response["count"] != count or len(response["frames"]) != count
                        or not response["independent"]):
                    raise ValueError("Incorrect frame count or runtime")
                return response
            except BaseException:
                # An unread or malformed answer cannot be paired with another turn.
                self.closed = True
                self.process.stdin.close()
                raise

    async def close(self):
        self.closed = True
        if self.readers:
            # Even a cancelled close must not interrupt a reader after a write.
            await asyncio.shield(asyncio.gather(*tuple(self.readers), return_exceptions=True))
        if self.process and self.process.returncode is None:
            self.process.stdin.close()
            try:
                await asyncio.wait_for(self.process.wait(), 8)
            except asyncio.TimeoutError:
                self.process.kill()
                await self.process.wait()


@dataclass(frozen=True)
class Owner:
    role: str
    session: str
    incarnation: int

    def __post_init__(self):
        if not self.role or not self.session or type(self.incarnation) is not int or self.incarnation < 1:
            raise ValueError("A role, a session and a positive connection generation are required")


@dataclass(frozen=True)
class PoseFrame:
    owner: Owner
    generation: int
    reply: str
    sample: int
    shape: tuple
    action: str


class ClientMedia:
    """Bounded per-owner compositor queue. The warmed worker outlives a session."""
    capabilities = LITE
    tracks = None
    chunk = 320

    def __init__(self, owner, predictor):
        self.owner = owner
        self.predictor = predictor
        self.generation = 1
        self.motion = None
        self.stats = dict(video_frames=0, cancelled=0, dropped=0)
        self.error = None
        self._pcm = bytearray()
        self._reply = None
        self._ended = False
        self._ready = deque()
        self._pending = set()
        self._stopped = self._released = False

    def queue_depth(self):
        return (len(self._pcm) + self.chunk*2 - 1) // (self.chunk*2) + len(self._ready)

    def idle(self):
        return not self._reply and not self._ready and not self._stopped and not self.motion

    def can_request_motion(self):
        return not self._stopped and self.motion is None

    def request_motion(self, name):
        if name not in ("nod", "wave", "idle") or not self.can_request_motion():
            return False
        self.motion = None if name == "idle" else name
        return True

    def switch_assets(self, assets, avatar):
        # A new owner requires a new client, even for the same renderer.
        return False

    def enqueue(self, wave, metadata, *, start, end, generation):
        if self._stopped or generation != self.generation:
            return False
        rid = metadata.get("id")
        if type(rid) is not str or not rid or len(rid) > 128 or self._ended:
            return False
        if start != (self._reply is None) or (not start and rid != self._reply):
            return False
        array = np.asarray(wave, dtype=np.float32)
        if array.ndim != 1 or not np.isfinite(array).all():
            raise ValueError("Expected finite mono audio")
        if len(self._pcm) + 2 * len(array) > MAX_SAMPLES * 2:
            raise BufferError("Local renderer input exceeds 30 s")
        samples = np.clip(np.rint(array * 32768), -32768, 32767).astype("<i2").tobytes()
        if not samples and not self._pcm:
            raise ValueError("Empty reply")
        self._reply = rid
        self._pcm.extend(samples)
        self._ended = end
        return True

    def prepare(self):
        # Bind the generation when the job is submitted, even if the caller
        # does not schedule its coroutine until after the next interruption.
        return self._prepare(self.generation)

    async def _prepare(self, expected):
        if expected != self.generation or self._stopped:
            self.stats["dropped"] += 1
            return None
        if not self._ended or not self._pcm:
            raise RuntimeError("No complete playback input")
        generation, rid, motion = self.generation, self._reply, self.motion
        raw = bytes(self._pcm)
        self._pcm.clear()
        job = asyncio.create_task(self.predictor.predict(raw))
        self._pending.add(job)
        try:
            result = await job
            if generation != self.generation or self._stopped:
                self.stats["dropped"] += 1
                return None
            frames = result["frames"]
            if (len(frames) != math.ceil(len(raw)*30/32000)
                    or any(len(row) != 32 or not all(map(math.isfinite, row)) for row in frames)):
                raise ValueError("Invalid mouth coefficients")
            self._ready.extend(PoseFrame(self.owner, generation, rid, LITE.sample_at(i),
                                         tuple(row), motion or "idle") for i, row in enumerate(frames))
            return dict(samples=len(raw)//2, frames=len(frames), inference_ms=result["elapsed_ms"])
        except asyncio.CancelledError:
            if generation == self.generation:
                self.cancel()
            raise
        except Exception as exc:
            if generation == self.generation:
                self.error = type(exc).__name__
                self.cancel()
                raise
            self.stats["dropped"] += 1
            return None
        finally:
            self._pending.discard(job)

    def take(self, owner, generation):
        if (self._stopped or owner != self.owner or generation != self.generation
                or not self._ready):
            return None
        frame = self._ready.popleft()
        self.stats["video_frames"] += 1
        if not self._ready:
            self._reply = self.motion = None
            self._ended = False
        return frame

    def cancel(self):
        if self._stopped:
            return
        self.generation += 1
        self.stats["cancelled"] += 1
        self._pcm.clear()
        self._ready.clear()
        self._ended = False
        self._reply = self.motion = None

    async def stop(self):
        self.cancel()
        self._stopped = True
        pending = tuple(self._pending)
        for job in pending:
            job.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        return True

    def release(self):
        if not self._stopped or any(not job.done() for job in self._pending):
            return False
        self.predictor = None
        self._released = True
        return True


def local_registry(worker):
    registry = RenderRegistry()
    async def allocate(owner):
        if not isinstance(owner, Owner):
            raise TypeError("Expected a trusted session owner")
        return ClientMedia(owner, worker)
    registry.register(LITE, allocate)
    return registry
