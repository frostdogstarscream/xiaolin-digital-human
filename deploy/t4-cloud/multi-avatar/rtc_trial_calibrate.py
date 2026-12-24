"""Measure the scheduler cost of a saturated synthetic shaped downlink.
No network, actual media, changes to timer resolution or Windows configuration.
"""
import asyncio
import json
import time

from rtc_trial_link import Downlink, wait_until


async def measure(profile, chunk, count, calibrated=False):
    clock = time.perf_counter if calibrated else time.monotonic
    start = clock()
    credit = 0.
    link = Downlink.for_profile(start, profile)
    excess = []
    for _ in range(count):
        now = clock()
        due = link.schedule(now, chunk, timer_credit=credit)
        if calibrated:
            credit = await wait_until(due, now)
        elif due > time.monotonic():
            await asyncio.sleep(max(0, due - time.monotonic()))
        excess.append(clock() - due)
    elapsed = clock() - start
    return dict(calibrated=calibrated, profile=profile, chunk=chunk, count=count, pauses=link.pauses,
                elapsed_ms=round(elapsed * 1000), mbps=round(link.size * 8 / elapsed / 1e6, 3),
                mean_extra_ms=round(sum(excess) * 1000 / count, 2),
                peak_extra_ms=round(max(excess) * 1000, 2))


async def calibrate():
    for profile, chunk, count in [('rate_only', 4096, 200), ('rate_only', 16384, 300),
                                  ('weak', 16384, 300)]:
        for enabled in (False, True):
            print(json.dumps(await measure(profile, chunk, count, enabled)), flush=True)


if __name__ == '__main__':
    asyncio.run(calibrate())
