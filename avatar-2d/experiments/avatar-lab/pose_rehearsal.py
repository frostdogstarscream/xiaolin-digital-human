"""Exercise the non-LiveTalking path with an existing, non-role PCM16 fixture."""
import argparse
import asyncio
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
import uuid

import numpy as np

from local_media import LITE, Owner, PoseWorker, local_registry


class Scene:
    """Offline input events are explicit. No cloud, speech recognition or audio output."""
    def __init__(self, registry, role="studio-amber", wake_word="琥珀"):
        self.registry = registry
        self.role = role
        self.wake_word = wake_word
        self.media = None
        self.connection = 0
        self.awake = False
        self.history = []

    async def connect(self):
        await self.disconnect()
        self.connection += 1
        owner = Owner(self.role, uuid.uuid4().hex, self.connection)
        self.media = await self.registry.open(LITE.backend, owner, LITE.delivery,
                                              fps=30, interrupt=True, actions=True)
        self.history.append("connected")
        return self.media

    def wake(self, word):
        if self.media and not self.awake and word == self.wake_word:
            self.awake = True
            self.history.append("awake")
            return True
        return False

    def question(self, reply, pcm, action):
        if not self.awake or not self.media:
            raise RuntimeError("Inactive session")
        media = self.media
        if action not in ("nod", "wave", "idle") or not pcm or len(pcm) % 2 or len(pcm) > 960000:
            raise ValueError("Invalid offline playback request")
        if not media.idle():
            self.history.append("barge")
            media.cancel()
        if not media.request_motion(action):
            raise ValueError("Unsupported action")
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)/32768
        for i in range(0, len(samples), 320):
            if not media.enqueue(samples[i:i+320], {"id": reply},
                                 start=i == 0, end=i+320 >= len(samples), generation=media.generation):
                media.cancel()
                raise RuntimeError("Refused media")
        self.history.append("question")
        return media.prepare()

    async def disconnect(self):
        if self.media:
            media, self.media = self.media, None
            self.awake = False
            if not await media.stop() or not media.release():
                raise RuntimeError("Media not quiesced")
            self.history.append("released")


def drain(media):
    frames = []
    while frame := media.take(media.owner, media.generation):
        frames.append(frame)
    return frames


def controls(frames):
    # A stylized puppet, not a gallery decoder. Map relative pose displacement
    # onto an aperture and a smile using a fixed, bounded projection.
    return [[f.sample, round(min(1., math.hypot(f.shape[24], f.shape[25])), 4),
             round(min(1., math.hypot(f.shape[14], f.shape[15])), 4)] for f in frames]


async def exercise(worker, raw):
    scene = Scene(local_registry(worker))
    first = await scene.connect()
    results = []
    try:
        assert not scene.wake("unrelated")
        assert scene.wake(scene.wake_word)
        results.append(await scene.question("r1", raw, "nod"))
        old = first.owner, first.generation
        assert first.take(*old).action == "nod"
        results.append(await scene.question("r2", raw, "wave"))
        assert first.take(*old) is None
        frames = drain(first)
        assert all(f.reply == "r2" and f.action == "wave" for f in frames)
        assert frames[-1].sample < len(raw)//2 <= LITE.sample_at(len(frames))
        assert first.idle()
        second = await scene.connect()
        assert not scene.awake and scene.wake(scene.wake_word)
        results.append(await scene.question("r1", raw, "idle"))
        assert second.take(*old) is None and first.take(*old) is None
        replay = drain(second)
        assert len(replay) == len(frames) and replay[0].owner != frames[0].owner
        assert all(f.action == "idle" for f in replay)
        values = controls(frames)
        assert len(set(tuple(x[1:]) for x in values)) > 1
    finally:
        await scene.disconnect()
    return dict(history=scene.history, replies=results, rate=LITE.fps,
                pose_controls=values, samples=len(raw)//2,
                parent_independent=not any(m in sys.modules for m in
                                           ("server.webrtc", "gateway50", "engine50", "livetalking_media")))


async def interruptions(worker, raw):
    scene = Scene(local_registry(worker))
    media = await scene.connect()
    try:
        scene.wake(scene.wake_word)
        short = raw[:len(raw)//4 * 2]
        stale = scene.question("same", short, "nod")
        fresh = scene.question("same", raw, "wave")
        assert await stale is None
        assert (await fresh)["samples"] == len(raw)//2
        assert drain(media)[0].action == "wave"
        sent = worker.sent
        old = asyncio.create_task(scene.question("before", short, "nod"))
        async with asyncio.timeout(10):
            while sent == worker.sent:
                if old.done():
                    raise RuntimeError("No write to worker")
                await asyncio.sleep(.001)
        followup = await scene.question("after", raw, "wave")
        assert await old is None and followup["samples"] == len(raw)//2
        assert all(f.reply == "after" for f in drain(media))
        assert media.stats["dropped"] == 2
        return dict(stale_before_start=True, stale_inflight=True,
                    dropped=media.stats["dropped"], worker_requests=worker.sent)
    finally:
        await scene.disconnect()


async def run(workspace, pcm, directory):
    raw = pcm.read_bytes()
    worker = await PoseWorker.start(workspace)
    try:
        report = await exercise(worker, raw)
        report["interruptions"] = await interruptions(worker, raw)
        report.update(worker=worker.info, input_sha256=sha256(raw).hexdigest())
    finally:
        await worker.close()
    report.update(exit_code=worker.process.returncode)
    assert report["exit_code"] == 0 and report["parent_independent"]
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "lite-replay.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report.pop("pose_controls")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workspace", type=Path)
    parser.add_argument("pcm", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    asyncio.run(run(args.workspace, args.pcm, args.directory))
