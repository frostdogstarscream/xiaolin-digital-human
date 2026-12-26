"""Time the first rolling pose window on two concurrent synthetic WebRTC peers."""
import argparse
import asyncio
from hashlib import sha256
import json
import math
from pathlib import Path
from time import perf_counter

import numpy as np

from local_media import PoseWorker
from server_pose_rehearsal import CrossLoop, compare, diagnostic_pcm, require, run_media_loop
from server_pose_stream import BLOCK, LIMIT, RIGHT, stream_routes
from server_pose_stream_rehearsal import PacedVisitor, check_fixtures, windows


# A fresh worker, one uninterrupted pair and one pair with an interruption.
# Reverse the order of the arms in the second block.
THREADS = (2, 4, 4, 2, 4, 2, 2, 4)


class SerialQueue:
    """Measure contention for the one worker, on the RTC clock only."""
    def __init__(self, predictor):
        self.inner = predictor
        self.lock = asyncio.Lock()
        self.reference = predictor.reference
        self.baselines = {}

    async def timed(self, pcm):
        queued = perf_counter()
        async with self.lock:
            begins = perf_counter()
            result = await self.inner.predict(pcm)
            done = perf_counter()
        worker_ms = result['elapsed_ms']
        if (type(worker_ms) not in (int, float) or not math.isfinite(worker_ms)
                or worker_ms < 0 or worker_ms > (done-begins)*1000 + 1):
            raise ValueError('Inconsistent inference timing')
        return result, dict(queue_ms=round(1000*(begins-queued), 2),
                            service_ms=round(1000*(done-begins), 2), worker_ms=worker_ms)

    async def predict(self, pcm):
        return (await self.timed(pcm))[0]


class WindowTimes:
    """Measure the accepted generation only, never the interrupted prefix."""
    def __init__(self, queue):
        self.queue = queue
        self.entries = []

    async def predict(self, pcm):
        loop = asyncio.get_running_loop()
        begin = loop.time()
        result, timing = await self.queue.timed(pcm)
        self.entries.append((begin, loop.time(), len(pcm)//2, timing))
        return result


class TimedVisitor(PacedVisitor):
    async def feed_reply(self, phase):
        self.meter = WindowTimes(self.media.predictor)
        self.media.predictor = self.meter
        await super().feed_reply(phase)

    async def interact(self, predictor, other):
        row = await super().interact(predictor, other)
        expected = [len(raw)//2 for raw, _, _ in windows(self.clip)]
        entries = self.meter.entries
        require(self.streaming and row['reused'] == 0
                and row['ahead_samples'] <= LIMIT and len(expected) == 3
                and [item[2] for item in entries] == expected
                and expected[0] == BLOCK+RIGHT, 'unexpected rolling windows')
        begin, end, _, timing = entries[0]
        first = self.events.times[self.first_index]
        require(self.start <= begin <= end <= first, 'unexpected pull order')
        row.update(timing, ready_ms=round((begin-self.start)*1000, 1),
                   result_ms=round((end-self.start)*1000, 1),
                   pull_wait_ms=round((first-end)*1000, 1),
                   next_queue_max_ms=max(item[3]['queue_ms'] for item in entries[1:]),
                   next_service_max_ms=max(item[3]['service_ms'] for item in entries[1:]))
        return row


def fixtures():
    wave = diagnostic_pcm()
    return wave, np.frombuffer(wave, dtype='<i2')[::-1].tobytes()


def threads_for(number):
    if type(number) is not int or not 0 <= number < len(THREADS):
        raise ValueError('Expected a registered trial')
    return THREADS[number]


def settings(number, compare_ort):
    setting = threads_for(number)
    if type(compare_ort) is not bool:
        raise ValueError('Expected a single pool experiment')
    base = dict(trial=number, threads=setting, arm='A' if setting == 2 else 'B')
    if compare_ort:
        base.update(threads=2, ort_threads=4 if setting == 4 else 0)
    return base


async def compare_pair(predictor, number, clips=None, *, compare_ort=False):
    profile = settings(number, compare_ort)
    a, b = fixtures() if clips is None else clips
    check_fixtures(a, b)
    queue = SerialQueue(predictor)
    for raw in (a, b):
        sizes = [len(part) for part, _, _ in windows(raw)]
        if len(sizes) != 3 or len(set(sizes)) != 3:
            raise ValueError('Expected exactly three distinct projection windows')
        await queue.predict(raw)
        key = sha256(raw).digest()
        queue.baselines[key] = list(queue.reference[key])
    sessions = await compare(queue, a, 2, visitor=TimedVisitor, factory=stream_routes,
                             offset=2*number, other_clip=b)
    for row in sessions:
        row.update(profile)
    return sessions


def resources(worker):
    import psutil
    root = psutil.Process(worker.process.pid)
    family = [root, *root.children(recursive=True)]
    cpu, peak = 0., 0
    for proc in family:
        times = proc.cpu_times()
        cpu += times.user + times.system
        peak += proc.memory_info().peak_wset
    return cpu, peak


async def measure(root, number, clips=None, *, replay=None, compare_ort=False):
    profile = settings(number, compare_ort)
    threads = profile['threads']
    worker = await PoseWorker.start(root, cpu_threads=threads, limit_ort=bool(profile.get('ort_threads')))
    try:
        if compare_ort:
            actual = worker.info.get('ort_threads')
            require(type(actual) is int and actual == profile['ort_threads']
                    and worker.info.get('threads') == 2, 'wrong CPU settings')
        before, _ = resources(worker)
        if replay is None:
            trial = compare_pair(CrossLoop(worker), number, clips, compare_ort=compare_ort)
            rows = await asyncio.to_thread(run_media_loop, asyncio.wait_for(trial, 60))
        else:
            require(clips is None, 'remote input must be generated')
            rows = await replay(number, worker)
        after, peak = resources(worker)
        require(len(rows) == 4 and after >= before and peak > 0, 'incomplete trial')
        for row in rows:
            require(all(type(row[k]) is type(v) and row[k] == v for k, v in profile.items()),
                    'unexpected trial or worker profile')
    finally:
        await worker.close()
        require(worker.closed and not worker.readers
                and worker.process.returncode == 0, 'worker exit')
    require(worker.sent == 16, 'worker requests')
    extra = dict(ort_threads=profile['ort_threads']) if compare_ort else {}
    return dict(trial=number, threads=threads, peak_wset_bytes=peak, **extra,
                cpu_ms=round((after-before)*1000, 2), loaded_ms=worker.info['loaded_ms'],
                requests=worker.sent, sessions=rows)


async def main(args):
    clips = None
    if args.synthetic_pair:
        if any(not p.is_file() or p.is_symlink() or p.stat().st_size > 7*32000
               for p in args.synthetic_pair):
            raise ValueError('Expected short local synthetic fixtures')
        clips = tuple(p.read_bytes() for p in args.synthetic_pair)
        check_fixtures(*clips)
    for i in range(len(THREADS)):
        data = await measure(args.root, i, clips, compare_ort=args.compare_ort)
        print(json.dumps(data, allow_nan=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--synthetic-pair', type=Path, nargs=2)
    parser.add_argument('--compare-ort', action='store_true',
                        help='Compare the ONNX pool only. Do not change PyTorch.')
    asyncio.run(main(parser.parse_args()))
