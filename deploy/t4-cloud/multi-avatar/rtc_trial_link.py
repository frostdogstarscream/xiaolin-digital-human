"""Loopback-only TCP link shaper for an isolated, synthetic TURN trial.
The destination is fixed by the runner. Optionally count RTP headers. Do not log packet contents.
"""
import asyncio
import time


# Test one impairment at a time without changing the original weak profile.
PROFILES = {'weak': (6, .30), 'rate_only': (6, 0), 'stall_only': (None, .30)}
LINK_MODES = {
    # mode: (local port, impairment, compensate timer, shape)
    'weak': (19485, 'weak', False, True),
    'tcp_probe': (19486, 'weak', False, False),
    'weak_probe': (19487, 'weak', False, True),
    'rate_only': (19490, 'rate_only', False, True),
    'stall_only': (19491, 'stall_only', False, True),
    'calibrated': (19492, 'weak', True, True),
    'calibrated_rate': (19493, 'rate_only', True, True),
}


def link_options(mode):
    if mode not in LINK_MODES:
        raise ValueError('Unknown loopback test mode')
    port, profile, calibrated, shape = LINK_MODES[mode]
    return dict(local_port=port, profile=profile, calibrated=calibrated, shape=shape)


class WireStats:
    """One TCP flow. Keep submitted bytes separate from drain and delivery."""
    def __init__(self, port, profile, calibrated, shape):
        self.info = dict(port=port, profile=profile, shaped=shape,
                         timer='credit16-v1' if calibrated else 'legacy')
        self.start = time.perf_counter()
        self.read = self.written = self.drained = self.blocks = 0
        self.sleep = self.drain = self.max_drain = self.max_wait = 0.
        self.closed = False
        self.points = []
        self.next_at = .5
        self.last = 0.
        self.ended = self.reason = None
        self.last_read = self.gap = None

    def received(self, now):
        elapsed = now - self.start
        if self.last_read is not None:
            self.gap = max(self.gap or 0., elapsed - self.last_read)
        self.last_read = elapsed

    def finish(self, reason, now):
        if self.ended is None:
            self.ended = now - self.start
            self.reason = reason

    def record(self, now, started, submitted, count, pauses):
        self.last = now - self.start
        self.drained += count
        self.blocks += 1
        self.sleep += submitted - started
        self.max_wait = max(self.max_wait, submitted - started)
        self.drain += now - submitted
        self.max_drain = max(self.max_drain, now - submitted)
        if self.last >= self.next_at and len(self.points) < 600:
            self.points.append([round(self.last*1000), self.read, self.written,
                                self.drained, pauses, round(self.sleep*1000), round(self.drain*1000)])
            self.next_at = self.last + .5

    def snapshot(self, pauses):
        ms = lambda value: None if value is None else round(value*1000,2)
        return dict(self.info, read=self.read, written=self.written, drained=self.drained,
                    stop_reason=self.reason,flow_ms=ms(self.ended),last_read_ms=ms(self.last_read),
                    max_read_gap_ms=ms(self.gap),
                    elapsed_ms=round(self.last*1000), pauses=pauses, blocks=self.blocks,
                    hold_ms=round(self.sleep*1000, 2), drain_ms=round(self.drain*1000, 2),
                    longest_hold_ms=round(self.max_wait*1000, 2),
                    longest_drain_ms=round(self.max_drain*1000, 2),
                    closed=self.closed, points=self.points.copy())


class Downlink:
    @classmethod
    def for_profile(cls, start, profile):
        if profile not in PROFILES:
            raise ValueError('Unknown link profile')
        mbps, stall = PROFILES[profile]
        return cls(start, mbps, stall=stall)

    def __init__(self, start, mbps=6, period=6, stall=.30):
        if (mbps is not None and mbps <= 0) or not 0 <= stall < period:
            raise ValueError('Invalid link profile')
        self.rate = mbps * 125000 if mbps is not None else None
        self.period, self.stall = period, stall
        self.next = start + period
        self.deadline = start
        self.pauses = self.size = 0

    def schedule(self, now, count, *, timer_credit=0.):
        # Optional, bounded compensation for the previous timer overshoot.
        # Never bank idle time, socket backpressure or an injected stall.
        base = max(now - max(0., min(timer_credit, .016)), self.deadline)
        if self.stall and now >= self.next:
            base = max(now, self.deadline) + self.stall
            self.next += (1 + int((now-self.next)/self.period))*self.period
            self.pauses += 1
        self.size += count
        self.deadline = base + (count/self.rate if self.rate else 0)
        return self.deadline


async def wait_until(due, scheduled_at):
    # A small block can use less than one scheduler tick. Carry only
    # the unused credit from schedule(), never additional processing time.
    if due <= scheduled_at:
        return min(scheduled_at - due, .016)
    remaining = due - time.perf_counter()
    if remaining <= 0:
        return 0.
    while remaining > 0:
        await asyncio.sleep(remaining)
        remaining = due - time.perf_counter()
    return min(-remaining, .016)


async def serve_link(host, port, local_port, ready, stats, *, shape=True, observer=None, profile="weak",
                     calibrated=False, measure=False, connector=None):
    if profile not in PROFILES:
        raise ValueError("Unknown link profile")

    sessions = set()

    async def relay(client, output):
        relay_task = asyncio.current_task()
        sessions.add(relay_task)
        remote = None
        tasks = []
        record = None
        wire = None
        try:
            open_link = asyncio.open_connection if connector is None else connector
            source, remote = await asyncio.wait_for(open_link(host, port), 5)
            clock = time.perf_counter if calibrated else time.monotonic
            link = Downlink.for_profile(clock(), profile)
            if measure:
                link.wire = wire = WireStats(local_port, profile, calibrated, shape)
            record = observer(link) if observer else None
            stats.append(link)

            async def pump(reader, writer, limit=False):
                timer_credit = 0.
                while True:
                    block = await reader.read(16384)
                    if not block:
                        return
                    if limit and wire:
                        wire.read += len(block)
                        wire.received(time.perf_counter())
                    if limit and record:
                        record.feed(block)
                    if limit and wire:
                        started = time.perf_counter()
                    if limit and shape:
                        now = clock()
                        due = link.schedule(now, len(block), timer_credit=timer_credit)
                        if calibrated:
                            timer_credit = await wait_until(due, now)
                        elif due > clock():
                            await asyncio.sleep(max(0, due-clock()))
                    writer.write(block)
                    if limit and wire:
                        submitted = time.perf_counter()
                        wire.written += len(block)
                    await writer.drain()
                    if limit and wire:
                        wire.record(time.perf_counter(), started, submitted, len(block), link.pauses)

            tasks = [asyncio.create_task(pump(client, remote)),
                     asyncio.create_task(pump(source, output, True))]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if wire:
                endings=[]
                for side,task in zip(('uplink','downlink'),tasks):
                    if task in done:
                        endings.append(side+('_cancel' if task.cancelled() else
                                            '_error' if task.exception() else '_eof'))
                wire.finish('+'.join(endings),time.perf_counter())
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            if wire:
                wire.finish('cancelled',time.perf_counter())
            for task in tasks:
                task.cancel()
            output.close()
            if remote:
                remote.close()
            await asyncio.gather(*tasks, return_exceptions=True)
            sessions.discard(relay_task)
            if wire:
                wire.closed = True
                if connector is not None:
                    link.pressure = source.report()
            if record:
                record.report()

    async with await asyncio.start_server(relay, '127.0.0.1', local_port) as server:
        ready.set()
        try:
            # start_server already accepts connections. On Python 3.12+
            # serve_forever waits for clients before propagating cancellation.
            # Close our sessions first, before __aexit__ waits for them.
            await asyncio.Future()
        finally:
            server.close()
            for connection in list(sessions):
                connection.cancel()
            await asyncio.gather(*sessions, return_exceptions=True)
