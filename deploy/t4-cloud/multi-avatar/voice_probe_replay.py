"""Replay the pinned pause with deterministic ASR timing, not a model accuracy test."""
import asyncio
import csv
from pathlib import Path
import sys

from voice_margin_replay import ContinuationGuard, split_clip


async def simulate(first, second, gap, offset_ms, width_ms, cost_ms, early, *, grace=False):
    """Hold if the modeled reply precedes both timeout and the release packet."""
    tick = 0
    finish = None
    pending = None
    guard = ContinuationGuard(margin=True, early=early, grace=grace)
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


async def replay(directory, compare_grace=False):
    samples=[split_clip(directory,name) for name in ('year','team','listen')]
    for ms in (20,40,80,100):
        costs = (310,360,380,400,420,430,440,450,460,470,480,490,510) if compare_grace else (
            310,330,350,360,380,400,420,430,450)
        for cost in costs:
            for variant in (False,True):
                early = compare_grace or variant
                grace = compare_grace and variant
                offsets = range(0,ms,4)
                releases = [await simulate(a,b,1200,off,ms,cost,early,grace=grace)
                            for a,b in samples for off in offsets]
                yield dict(packet_ms=ms,cost_ms=cost,start_ms=80 if early else 160,
                           **({'grace_ms':60 if grace else 0} if compare_grace else {}),
                           trials=len(releases),early=sum(releases),protected=len(releases)-sum(releases))


async def main(directory, compare_grace=False):
    writer=None
    async for row in replay(directory,compare_grace):
        if writer is None:
            writer=csv.DictWriter(sys.stdout,fieldnames=list(row),lineterminator="\n")
            writer.writeheader()
        writer.writerow(row)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    parser.add_argument("--grace",action="store_true")
    args=parser.parse_args()
    asyncio.run(main(args.directory,args.grace))
