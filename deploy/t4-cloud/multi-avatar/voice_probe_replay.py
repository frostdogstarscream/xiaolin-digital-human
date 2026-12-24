"""Replay the pinned pause with deterministic ASR timing, not a model accuracy test."""
import asyncio
import csv
from pathlib import Path
import sys

from voice_margin_replay import ContinuationGuard, split_clip


async def simulate(first, second, gap, offset_ms, width_ms, cost_ms, early):
    """Hold if the modeled reply precedes both timeout and the release packet."""
    tick = 0
    finish = None
    pending = None
    guard = ContinuationGuard(margin=True, early=early)
    async def fake_probe(_):
        nonlocal finish, pending
        finish = tick + min(cost_ms, round(1000*guard.probe_timeout))
        pending = asyncio.get_running_loop().create_future()
        await pending
        ok = cost_ms < round(1000*guard.probe_timeout)
        return ('hold' if ok else 'timeout', cost_ms if ok else round(1000*guard.probe_timeout))
    guard._probe = fake_probe
    body = bytes(offset_ms*32) + first + bytes(gap*32) + second
    end = offset_ms*32 + len(first) + gap*32
    stride = width_ms*32
    try:
        for i in range(0,len(body)-stride+1,stride):
            tick = (i+stride)//32
            if pending and not pending.done() and finish < tick:
                pending.set_result(True)
                await asyncio.sleep(0)
            before = guard.task
            guard.feed(body[i:i+stride],True)
            if guard.task and guard.task is not before:
                await asyncio.sleep(0)
            if guard.done and i < end + 100*32:
                return 1
            if guard.late_resumes:
                return 1
            if guard.holds and guard.resume_count and i>=end+100*32:
                return 0
        raise AssertionError("No resolved hesitation")
    finally:
        guard.reset()


async def replay(directory):
    samples=[split_clip(directory,name) for name in ('year','team','listen')]
    for ms in (20,40,80,100):
        for cost in (310,330,350,360,380,400,420,430,450):
            for early in (False,True):
                offsets = range(0,ms,4)
                releases = [await simulate(a,b,1200,off,ms,cost,early)
                            for a,b in samples for off in offsets]
                yield dict(packet_ms=ms,cost_ms=cost,start_ms=80 if early else 160,
                           trials=len(releases),early=sum(releases),protected=len(releases)-sum(releases))


async def main(directory):
    writer=None
    async for row in replay(directory):
        if writer is None:
            writer=csv.DictWriter(sys.stdout,fieldnames=list(row),lineterminator="\n")
            writer.writeheader()
        writer.writerow(row)


if __name__=='__main__':
    asyncio.run(main(Path(sys.argv[1])))
