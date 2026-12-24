"""Loopback-only TCP link shaper for an isolated, synthetic TURN trial.
The destination is fixed by the runner. Optionally count RTP headers. Do not log packet contents.
"""
import asyncio
import time


class Downlink:
    def __init__(self, start, mbps=6, period=6, stall=.30):
        if mbps <= 0 or not 0 <= stall < period:
            raise ValueError('Invalid link profile')
        self.rate = mbps * 125000
        self.period, self.stall = period, stall
        self.next = start + period
        self.deadline = start
        self.pauses = self.size = 0

    def schedule(self, now, count):
        if now >= self.next:
            self.deadline = max(now, self.deadline) + self.stall
            self.next += (1 + int((now-self.next)/self.period))*self.period
            self.pauses += 1
        self.size += count
        self.deadline = max(now, self.deadline) + count/self.rate
        return self.deadline


async def serve_link(host, port, local_port, ready, stats, *, shape=True, observer=None):
    async def relay(client, output):
        remote = None
        tasks = []
        record = None
        try:
            source, remote = await asyncio.wait_for(asyncio.open_connection(host, port), 5)
            link = Downlink(time.monotonic())
            stats.append(link)
            record = observer(link) if observer else None

            async def pump(reader, writer, limit=False):
                while True:
                    block = await reader.read(16384)
                    if not block:
                        return
                    if limit and record:
                        record.feed(block)
                    if limit and shape:
                        due = link.schedule(time.monotonic(), len(block))
                        await asyncio.sleep(max(0, due-time.monotonic()))
                    writer.write(block)
                    await writer.drain()

            tasks = [asyncio.create_task(pump(client, remote)),
                     asyncio.create_task(pump(source, output, True))]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            output.close()
            if remote:
                remote.close()
            await asyncio.gather(*tasks, return_exceptions=True)
            if record:
                record.report()

    async with await asyncio.start_server(relay, '127.0.0.1', local_port) as server:
        ready.set()
        await server.serve_forever()
