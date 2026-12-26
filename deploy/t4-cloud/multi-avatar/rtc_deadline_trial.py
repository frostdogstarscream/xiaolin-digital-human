"""Timer-only experiment for the offline startup sender.

Never changes the event loop clock, Windows timer resolution or the renderer.
An early callback rechecks the encoder's high-resolution time domain. A
native update still wins through the existing InitialRate.release method.
"""
import asyncio
from collections import Counter
import json
import platform
import statistics
import time


class Deadline:
    """A cancellable call_later handle with bounded corrections, no busy loop."""

    def __init__(self, delay, release, *, schedule=None, clock=time.perf_counter_ns, resolution=None):
        if type(delay) not in (int, float) or not 0 < delay <= 10 or not callable(release):
            raise ValueError("Invalid trial timer")
        self.schedule = schedule or asyncio.get_running_loop().call_later
        self.clock = clock
        self.tick = time.get_clock_info("monotonic").resolution if resolution is None else resolution
        if not 0 < self.tick <= .05:
            raise ValueError("Unexpected loop resolution")
        self.expiry = clock() + round(delay * 1e9)
        self.release = release
        self.generation = self.attempts = 0
        self.error = None
        self.initial_margin_us = None
        self.event = None
        self._set(delay)

    def _set(self, delay):
        self.generation += 1
        current = self.generation
        self.event = self.schedule(delay, lambda: self._check(current))

    def cancel(self):
        self.generation += 1
        self.release = None
        if self.event is not None:
            self.event.cancel()
            self.event = None

    def _check(self, generation):
        if generation != self.generation or self.release is None:
            return
        self.event = None
        gap = self.clock() - self.expiry
        if self.attempts == 0:
            self.initial_margin_us = gap // 1000
        if gap < 0:
            if self.attempts < 3:
                self.attempts += 1
                # The loop may wake on a coarse monotonic tick. Only add
                # a guard tick on a retry. Do not spin or delay normal timers.
                try:
                    self._set(-gap / 1e9 + self.tick)
                    return
                except Exception:
                    self.error = 'schedule'
            else:
                self.error = 'early'
        # Also restore on scheduler failure and mark that observation invalid.
        invoke = self.release
        self.cancel()
        invoke()


def report(rows, count):
    if (type(rows) is not list or type(count) is not int or count < 1 or len(rows) != 2*count
            or any(not isinstance(x, dict) for x in rows)):
        raise ValueError("Incomplete trial")
    result = {}
    for arm in 'AB':
        ordered = sorted((r for r in rows if r['arm'] == arm), key=lambda r: r['index'])
        if len(ordered) != count:
            raise ValueError("Missing comparison")
        for n, r in enumerate(ordered):
            numbers = [r[k] for k in ('index', 'initial_margin_us', 'elapsed_us', 'checks', 'loop_us')]
            if (any(type(x) is not int for x in numbers) or r['index'] != n
                    or not 0 <= r['checks'] <= 3 or r['elapsed_us'] <= 0 or r['loop_us'] < 0
                    or r['error'] not in (None, 'schedule', 'early')
                    or arm == 'A' and (r['checks'] or r['error'] or
                                       r['initial_margin_us'] != r['elapsed_us'] - 1_250_000)
                    or arm == 'B' and bool(r['checks']) != (r['initial_margin_us'] < 0)):
                raise ValueError("Malformed observation")
        us = sorted(r['elapsed_us'] for r in ordered)
        result[arm] = dict(count=len(us), minimum=min(us), median=statistics.median(us),
                           p95=us[(len(us)*95+99)//100-1], maximum=max(us),
                           initial_early=sum(r['initial_margin_us'] < 0 for r in ordered),
                           early=sum(x < 1_250_000 for x in us),
                           outside=sum(not 1_230_000 <= x <= 1_500_000 for x in us),
                           errors=sum(r['error'] is not None for r in ordered),
                           corrections=dict(sorted(Counter(r['checks'] for r in ordered).items())))
    return result


async def measure(count=240):
    """Stagger registrations under a periodic 20 ms synthetic media heartbeat."""
    if type(count) is not int or not 1 <= count <= 240:
        raise ValueError("Unknown trial size")
    loop = asyncio.get_running_loop()
    rows, timers = [], []
    finished = asyncio.Event()

    def register(index, arm):
        start = time.perf_counter_ns()
        loop_start = loop.time()

        def complete():
            elapsed = (time.perf_counter_ns()-start) // 1000
            loop_us = round((loop.time()-loop_start)*1e6)
            rows.append(dict(index=index, arm=arm, elapsed_us=elapsed, loop_us=loop_us,
                             initial_margin_us=timer.initial_margin_us if arm == 'B' else elapsed-1_250_000,
                             checks=timer.attempts if arm == 'B' else 0,
                             error=timer.error if arm == 'B' else None))
            if len(rows) == count*2:
                finished.set()

        timer = Deadline(1.25, complete) if arm == 'B' else loop.call_later(1.25, complete)
        timers.append(timer)

    async def heartbeat():
        while not finished.is_set():
            await asyncio.sleep(.020)

    beat = asyncio.create_task(heartbeat())
    try:
        for index in range(count):
            for side in ('BA' if index % 2 else 'AB'):
                register(index, side)
            await asyncio.sleep((3 + 7 * index % 23) / 1000)
        await asyncio.wait_for(finished.wait(), 4)
    finally:
        for timer in timers:
            timer.cancel()
        beat.cancel()
        await asyncio.gather(beat, return_exceptions=True)
    return dict(python=platform.python_version(), system=platform.system(), loop=type(loop).__name__,
                tick_ns=round(time.get_clock_info('monotonic').resolution * 1e9),
                stamp_ns=round(time.get_clock_info('perf_counter').resolution * 1e9),
                duration_us=1_250_000, summary=report(rows, count), records=rows)


if __name__ == '__main__':
    print(json.dumps(asyncio.run(measure()), separators=(',', ':')))
