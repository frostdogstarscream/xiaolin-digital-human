"""Start a short-lived pair of observation links on the validation client.
Run with unbuffered stdout. Send a newline on stdin to stop both listeners.
"""
import asyncio
import itertools
import json
import sys
import threading
import time

from rtc_trial_link import serve_link
from rtc_trial_sequences import TurnFrames


def emit(**fields):
    print(json.dumps(dict(ms=round(time.time()*1000), **fields)), flush=True)


class LinkStats:
    def __init__(self, link):
        self.link = link

    def feed(self, data):
        pass

    def report(self):
        emit(kind='weak', link_bytes=self.link.size, pauses=self.link.pauses)


class Probe(TurnFrames):
    def __init__(self, kind, flow, link):
        super().__init__()
        self.kind, self.flow, self.link = kind, flow, link
        self.last = None
        self.last_time = time.monotonic()
        self.start = self.last_time
        emit(kind=kind, flow=flow, event='open')

    def feed(self, data):
        super().feed(data)
        if time.monotonic()-self.last_time >= .5:
            self.report()

    def report(self):
        self.last_time = time.monotonic()
        now = self.snapshot()
        if now and now != self.last:
            emit(kind=self.kind, flow=self.flow, counts=now, pauses=self.link.pauses,
                 link_bytes=self.link.size, elapsed_ms=round((self.last_time-self.start)*1000))
        self.last = now


async def main():
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def listen():
        sys.stdin.readline()
        loop.call_soon_threadsafe(stop.set)

    threading.Thread(target=listen, daemon=True).start()
    tasks = []
    flow = itertools.count(1)
    try:
        links = [('weak', 19485)] if sys.argv[1:] == ['--weak'] else [
            ('tcp_probe', 19486), ('weak_probe', 19487),
            ('rate_only', 19490), ('stall_only', 19491), ('calibrated', 19492)]
        for kind, port in links:
            ready = asyncio.Event()
            task = asyncio.create_task(serve_link(
                '192.0.2.94', 6478, port, ready, [], shape=kind!='tcp_probe',
                calibrated=kind=='calibrated',
                profile=kind if kind in ('rate_only', 'stall_only') else 'weak',
                observer=LinkStats if kind=='weak' else lambda link, name=kind: Probe(name, next(flow), link)))
            tasks.append(task)
            await asyncio.wait_for(ready.wait(), 3)
        emit(ready=True)
        await asyncio.wait_for(stop.wait(), 900)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == '__main__':
    asyncio.run(main())
