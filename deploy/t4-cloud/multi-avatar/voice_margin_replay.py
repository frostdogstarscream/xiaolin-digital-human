"""Measure the pause limit in isolation, assuming a correct, timely ASR hold."""
import asyncio
import csv
import hashlib
from pathlib import Path
import re
import struct
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "avatar-2d" / "experiments" / "qwen-realtime-v2"))
from adaptive_endpoint import ContinuationGuard


def split_clip(directory, name):
    body = (directory / (name + ".pcm")).read_bytes()
    bench = (HERE / "peizong_voice_test.cjs").read_text(encoding="utf8")
    pattern = r'"' + name + r'"\s*:\s*"([a-f0-9]{64})"'
    if re.search(pattern, bench)[1] != hashlib.sha256(body).hexdigest():
        raise ValueError("Locked fixture required")
    pcm = [v for v, in struct.iter_unpack("<h", body)]
    # Match the energy search in peizong_voice_test.cjs at 16 kHz, 16-bit mono.
    cut = min(range(int(.36 * len(pcm)), int(.59 * len(pcm)), 160),
              key=lambda i: sum(x*x for x in pcm[i:i+320])) + 160
    return body[:2*cut], body[2*cut:]


async def simulate(first, second, gap, offset, margin):
    async def incomplete(_):
        return "hold"

    guard = ContinuationGuard(incomplete, margin=margin)
    voice = bytes(offset) + first + bytes(gap * 32) + second
    end = offset + len(first) + gap * 32
    released = False
    try:
        for i in range(0, len(voice)-639, 640):
            guard.feed(voice[i:i+640], True)
            # Only score the inserted hesitation, never a later, genuine stop.
            if guard.done and i < end + 100*32:
                released = True
            if guard.task and not guard.task.done():
                await asyncio.sleep(0)
        if not guard.holds:
            raise AssertionError("ASR hold did not execute")
        return int(released)
    finally:
        guard.reset()


async def replay(directory):
    for name in ("year", "team", "listen"):
        first, second = split_clip(directory, name)
        for ms in (800, 1000, 1200):
            for margin in (False, True):
                offsets = range(0, 640, 16)
                events = [await simulate(first, second, ms, pos, margin) for pos in offsets]
                yield dict(clip=name, extra_ms=ms, hold_limit_ms=1360 if margin else 1240,
                           offsets=len(events), early=sum(events), protected=len(events)-sum(events))


async def main(directory):
    writer = None
    async for row in replay(directory):
        if writer is None:
            writer = csv.DictWriter(sys.stdout, fieldnames=list(row), lineterminator="\n")
            writer.writeheader()
        writer.writerow(row)


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
