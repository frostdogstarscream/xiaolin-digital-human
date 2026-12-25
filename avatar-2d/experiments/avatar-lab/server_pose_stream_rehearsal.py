"""Compare whole-utterance and rolling inference with paced synthetic inputs.

Only loopback H.264/Opus and generated fixtures are used. The first pull time
is an audio producer measurement, not the time a user hears audio.
"""
import argparse
import asyncio
from hashlib import sha256
import json
import math
from pathlib import Path

import numpy as np

from local_media import PoseWorker
from server_pose import SAMPLES, SPEC, routes
from server_pose_rehearsal import (CrossLoop, Visitor, alignment, compare, diagnostic_pcm,
                                   require, run_media_loop)
from server_pose_stream import BLOCK, FOLLOWING, LEFT, RIGHT, STREAM, stream_routes


def windows(clip):
    """Independent mapping for the test oracle and the offline worker allowlist."""
    samples = len(clip) // 2
    for i in range(0, samples, BLOCK):
        end = min(i + BLOCK, samples)
        context = max(0, i - LEFT)
        hi = min(samples, end + (RIGHT if not i else FOLLOWING))
        yield (clip[2*context:2*hi], (i-context)*30//16000, math.ceil((end-i)*30/16000))


class Observations(list):
    def __init__(self):
        super().__init__()
        self.times = []

    def append(self, record):
        self.times.append(asyncio.get_running_loop().time())
        super().append(record)


class PacedVisitor(Visitor):
    def __init__(self, role, number, clip):
        super().__init__(role, number, clip)
        self.events = Observations()

    async def feed_reply(self, phase):
        loop = asyncio.get_running_loop()
        self.streaming = self.media.capabilities == STREAM
        self.start = loop.time()
        self.first_index = len(self.events)
        pcm = np.frombuffer(self.clip, dtype="<i2").astype(np.float32) / 32768
        for first in range(0, len(pcm), SAMPLES):
            stop = min(first+SAMPLES, len(pcm))
            target = self.start + stop/SPEC.sample_rate
            await asyncio.sleep(max(0., target-loop.time()))
            require(self.media.enqueue(pcm[first:stop], {"id": "shared-fixture-id"},
                                       start=not first, end=stop == len(pcm), generation=phase),
                    "refused current generation")
        self.tail = loop.time()

    def coefficients(self, predictor):
        if not self.streaming:
            return super().coefficients(predictor)
        values = []
        for raw, skip, n in windows(self.clip):
            poses = predictor.reference[sha256(raw).digest()]
            require(skip+n <= len(poses), "missing prediction")
            values.extend(poses[skip:skip+n])
        return values

    async def interact(self, predictor, other):
        row = await super().interact(predictor, other)
        first = self.events.times[self.first_index]
        ref = predictor.baselines[sha256(self.clip).digest()]
        fresh = self.coefficients(predictor)
        require(len(fresh) == len(ref) and np.ptp(ref) > .2, "missing full reference")
        delta = np.abs(np.array(ref)-fresh)
        stats = self.media.stats
        require(stats.get("early_starts", 0) == int(first < self.tail), "early start counter")
        row.update(round=self.number, role=self.role, arm="B" if self.streaming else "A",
                   first_pull_ms=round(1000*(first-self.start), 1),
                   input_ms=round(1000*(self.tail-self.start), 1),
                   lead_ms=round(1000*(self.tail-first), 1),
                   starved=stats.get("starved_ticks", 0),
                   windows=stats.get("windows", 0), reused=stats.get("reused", 0),
                   ahead_samples=stats.get("peak_ahead", 0),
                   batch_corr=round(float(np.corrcoef(ref, fresh)[1, 0]), 5),
                   batch_mae=round(float(np.mean(delta)), 5),
                   batch_p95=round(float(np.percentile(delta, 95)), 5))
        return row


def check_fixtures(a, b):
    """Reject pairs where one isolated signal alone could trip the cross-talk gate."""
    if any(not isinstance(x, bytes) or len(x) % 2 or not 32000 <= len(x) <= 7*32000
           for x in (a, b)):
        raise ValueError("Use two 1 to 7 second mono PCM16 synthetic fixtures")
    for source, other in ((a, b), (b, a)):
        x = np.frombuffer(source, "<i2")
        y = np.frombuffer(other, "<i2")
        if not np.any(x) or not np.any(y):
            raise ValueError("Silent reference")
        _, overlap = alignment(np.pad(x, len(y)), y)
        if overlap >= .3:
            raise ValueError("Ambiguous reference pair with silence padding")


async def compare_stream(predictor, rounds, *, extended=False, pair=None):
    if type(rounds) is not int or rounds not in (4, 8, 12):
        raise ValueError("use complete ABBA blocks")
    if pair is not None:
        if extended:
            raise ValueError("Select one fixture mode")
        pcm, other = pair
    else:
        pcm = diagnostic_pcm() * (2 if extended else 1)
        other = np.frombuffer(pcm, dtype="<i2")[::-1].tobytes()
    check_fixtures(pcm, other)
    predictor.baselines = {}
    for raw in (pcm, other):
        key = sha256(raw).digest()
        await predictor.predict(raw)
        predictor.baselines[key] = list(predictor.reference[key])
    rows = []
    for n in range(rounds):
        factory = routes if n % 4 in (0, 3) else stream_routes
        rows.extend(await compare(predictor, pcm, 1, visitor=PacedVisitor, factory=factory,
                                  offset=n, other_clip=other))
    return rows


async def main(args):
    pair = None
    if args.synthetic_pair:
        if any(path.stat().st_size > 7*32000 for path in args.synthetic_pair):
            raise ValueError("Synthetic fixture too large")
        pair = [path.read_bytes() for path in args.synthetic_pair]
    worker = await PoseWorker.start(args.workspace)
    try:
        predictor = CrossLoop(worker)
        trial = compare_stream(predictor, args.rounds, extended=args.extended, pair=pair)
        sessions = await asyncio.to_thread(run_media_loop, asyncio.wait_for(trial, 30*args.rounds))
    finally:
        await worker.close()
    require(worker.closed and not worker.readers and worker.process.returncode == 0, "worker exit")
    return dict(rounds=args.rounds, sent=worker.sent, sessions=sessions)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workspace", type=Path)
    fixtures = parser.add_mutually_exclusive_group()
    fixtures.add_argument("--extended", action="store_true")
    fixtures.add_argument("--synthetic-pair", type=Path, nargs=2, metavar=("A", "B"))
    parser.add_argument("--rounds", choices=(4, 8, 12), default=4, type=int)
    print(json.dumps(asyncio.run(main(parser.parse_args())), allow_nan=False))
