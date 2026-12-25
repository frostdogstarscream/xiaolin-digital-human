"""Two in-memory synthetic roles, real CPU pose inference and loopback WebRTC."""
import argparse
import asyncio
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
from unittest.mock import patch

import numpy as np

from local_media import PoseWorker
from server_pose import PALETTE, SAMPLES, SPEC, routes
from server_media_rehearsal import Probe, require, run_media_loop


def diagnostic_pcm():
    """Deterministic formant bursts. No recorded speech, provider or voice assets."""
    # A periodic sweep could produce a strong correlation with its own reversal.
    # Change the excitation and filter spacing for each uneven burst.
    frames = np.arange(49172, dtype=np.int64)
    pcm = np.zeros_like(frames, dtype=np.float64)
    for j, rate in enumerate((135, 187, 153, 212, 146, 191, 163, 148, 119, 177)):
        start, end = (j * 4673, j * 4673 + 2791 + j*337 % 1500)
        t = frames[start:end]
        position = np.arange(len(t))
        env = np.minimum(1., np.minimum(position, len(t)-position) / 483)
        v = 2*np.pi*position/16000*(rate+(position/len(t)-.5)*(j%3-1)*24)
        f1, f2 = (390+((j*229)%541), 1040+((j*991)%1351))
        for k in range(1, 18):
            amp = (.3/k + math.exp(-((rate*k-f1)/140)**2)
                   + .45*math.exp(-((rate*k-f2)/210)**2))
            pcm[start:end] += np.sin(k*v)*amp*env
    return np.rint(pcm*(16000/np.max(np.abs(pcm)))).astype("<i2").tobytes()


class CrossLoop:
    """Keep child IPC on the proactor and the RTC transport on its own loop."""
    def __init__(self, worker):
        self.worker = worker
        self.owner = asyncio.get_running_loop()
        self.reference = {}

    async def predict(self, pcm):
        job = asyncio.run_coroutine_threadsafe(self.worker.predict(pcm), self.owner)
        result = await asyncio.wrap_future(job)
        self.reference[sha256(pcm).digest()] = [
            min(1., math.hypot(row[24], row[25])) for row in result["frames"]]
        return result


def alignment(have, want):
    """Correlation and sample offset for the full reference, without saving PCM."""
    full = np.array(have, dtype=np.float64)
    ref = np.array(want, dtype=np.float64)
    require(0 < len(ref) <= len(full), "not enough decoded samples")
    n = 1 << (len(full) + len(ref) - 2).bit_length()
    conv = np.fft.irfft(np.fft.rfft(full, n) * np.fft.rfft(ref[::-1], n), n)
    energies = np.cumsum(np.r_[0., np.square(full)])
    denom = np.sqrt((energies[len(ref):] - energies[:-len(ref)]) * np.dot(ref, ref))
    corr = conv[len(ref)-1:len(full)] / np.maximum(1., denom)
    peak = int(np.argmax(corr))
    return peak, round(float(corr[peak]), 5)


class Visitor(Probe):
    def __init__(self, role, number, clip):
        super().__init__(role, number)
        self.clip = clip
        self.signal = []
        self.mouth = []
        self.started = asyncio.Event()
        self.finished = asyncio.Event()

    def send(self, phase, prefix=False):
        if not phase:
            return
        pcm = np.frombuffer(self.clip, dtype="<i2").astype(np.float32) / 32768
        if prefix:
            pcm = pcm[:16000]
        for first in range(0, len(pcm), SAMPLES):
            accepted = self.media.enqueue(
                pcm[first:first+SAMPLES], {"id": "shared-fixture-id"}, start=first == 0,
                end=first+SAMPLES >= len(pcm), generation=phase)
            require(accepted, "refused current generation")

    async def feed_reply(self, phase):
        self.send(phase)

    def coefficients(self, predictor):
        return predictor.reference[sha256(self.clip).digest()]

    async def sample_track(self, kind):
        previous = None
        while not self.finished.is_set():
            sample = await self.received[kind].recv()
            if previous is not None:
                step = float((sample.pts-previous)*sample.time_base)
                require(.019 <= step <= .021, "gap or replay")
            previous = sample.pts
            if kind == "audio":
                require(sample.sample_rate == 48000 and sample.samples == 960, "Opus clock")
                pcm = sample.to_ndarray().reshape(-1, len(sample.layout.channels))
                self.signal.extend(pcm[::3].mean(axis=1))
            else:
                image = sample.to_ndarray(format="rgb24")
                require(image.shape == (256, 192, 3), "incorrect dimensions")
                corner = image[:14, :14].mean(axis=(0, 1))
                require(np.max(np.abs(corner-PALETTE[self.role])) < 17, "crossed role")
                height = np.count_nonzero(image[134:189, 96, 0] < 110)
                self.mouth.append(max(0., (height/2-2)/22))
            if len(self.signal) >= 6*SAMPLES and len(self.mouth) >= 6:
                self.started.set()
            require(len(self.signal) <= 16*16000 and len(self.mouth) <= 16*SPEC.fps, "overrun")

    async def interact(self, predictor, other):
        tasks = [asyncio.create_task(self.sample_track(kind)) for kind in ("video", "audio")]
        try:
            await asyncio.wait_for(self.started.wait(), 6)
            previous = 0
            if self.number % 2:
                self.send(self.media.generation, prefix=True)
                while len(self.events) < 8:
                    require(not self.media.error, "prefix failed")
                    await asyncio.sleep(.005)
                self.media.cancel()
                previous = len(self.events)
                require(not any(e["end"] for e in self.events), "interruption missed")
                require(self.media.idle(), "cancel kept old clip")
                require(not self.media.enqueue([.1], {"id": "shared-fixture-id"}, start=True,
                                                end=True, generation=self.media.generation-1),
                        "accepted old block")
            await self.feed_reply(self.media.generation)
            while len(self.events) <= previous or not self.events[-1]["end"]:
                require(not self.media.error, "predictor failed")
                for task in tasks:
                    if task.done():
                        task.result()
                await asyncio.sleep(.02)
            await asyncio.sleep(.52)
            self.finished.set()
            await asyncio.gather(*tasks)
            current = self.events[previous:]
            samples = len(self.clip)//2
            size = math.ceil(samples/SAMPLES)
            require(len(current) == size and current[0]["status"] == "start", "head count")
            require(sum(e["end"] for e in current) == 1 and current[-1]["played_ms"] == samples/16,
                    "partial tail")
            require(all(e["generation"] == self.media.generation for e in current), "old generation")
            pos, audio = alignment(self.signal, np.frombuffer(self.clip, dtype="<i2"))
            _, cross = alignment(self.signal, np.frombuffer(other, dtype="<i2"))
            original = self.coefficients(predictor)
            expected = [original[k*30//SPEC.fps] for k in range(size)]
            frame, pose = alignment(self.mouth, expected)
            residual = np.array(self.mouth[frame:frame+size])-expected
            mae = float(np.mean(np.abs(residual)))
            offset = round((frame*SAMPLES - pos)/16, 3)
            sent = self.media.stats["sent_samples"]
            require(sent == previous*SAMPLES + samples, "samples crossed interruption")
            result = dict(pose_range=round(float(np.ptp(expected)), 4),
                          sent_samples=sent, interrupted_blocks=previous, poses=len(original),
                          audio_frames=len(self.signal)//SAMPLES, video_frames=len(self.mouth),
                          audio_match=audio, other_match=cross, pose_match=pose,
                          aperture_mae=round(mae, 5), relative_start_ms=offset)
            require(np.ptp(expected) > .2 and audio > .8 and cross < .3 and pose > .97 and mae < .05 and abs(offset) <= 60,
                    "media evidence " + json.dumps(result))
            return result
        finally:
            self.finished.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def compare(predictor, pcm, rounds, *, visitor=Visitor, factory=routes, offset=0,
                  other_clip=None):
    counterpart = (np.frombuffer(pcm, dtype="<i2")[::-1].tobytes()
                   if other_clip is None else other_clip)
    clips = [pcm, counterpart]
    require(clips[0] != clips[1], "need distinct synthetic fixtures")
    host = factory(predictor)
    stats = []
    with patch("aioice.ice.get_host_addresses", return_value=["127.0.0.1"]):
        for number in range(offset, offset + rounds):
            guests = [visitor(role, number, audio) for role, audio in zip(PALETTE, clips)]
            try:
                await asyncio.gather(*(v.open(host) for v in guests))
                result = await asyncio.gather(*(v.interact(predictor, clips[1-i])
                                                for i, v in enumerate(guests)),
                                              return_exceptions=True)
                for row in result:
                    if isinstance(row, BaseException):
                        raise row
                    stats.append(row)
            finally:
                await asyncio.gather(*(v.close() for v in guests))
    require(not any(k in sys.modules for k in ("livetalking_media", "gateway50", "rtc_manager")),
            "unexpected host import")
    return stats


async def main(args):
    pcm = args.synthetic.read_bytes() if args.synthetic else diagnostic_pcm()
    require(32000 <= len(pcm) <= 8*32000 and len(pcm) % 2 == 0, "short mono PCM16 required")
    worker = await PoseWorker.start(args.workspace)
    try:
        predictor = CrossLoop(worker)
        rows = await asyncio.to_thread(
            run_media_loop, asyncio.wait_for(compare(predictor, pcm, args.rounds), 30*args.rounds))
    finally:
        await worker.close()
    require(worker.closed and not worker.readers and worker.process.returncode == 0, "worker exit")
    return dict(rounds=args.rounds, sent=worker.sent, sessions=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workspace", type=Path)
    parser.add_argument("synthetic", nargs="?", type=Path)
    parser.add_argument("--rounds", choices=range(1, 13), default=1, type=int)
    print(json.dumps(asyncio.run(main(parser.parse_args()))))
