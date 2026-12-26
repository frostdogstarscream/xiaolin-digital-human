"""Offline recovery experiments on the private, single-peer TURN fixture only.

The return delay applies equally to every client datagram after the first
path reading. Drop only selected *original* RTP video before the TURN leg.
Do not retain any packet, stream ID, address or RTP phase in the report.
"""
import asyncio
from collections import deque
from time import perf_counter

TIMES = (2000, 8000, 14000)
FAULTS = {
    'clean': (0, 0), 'delay': (0, 150),
    'burst': (48, 0), 'both': (48, 150), 'light': (8, 150),
}
ARMS = {'A': 'observe', 'B': 'limit'}


class Loss:
    def __init__(self, fault):
        self.width, self.delay = FAULTS[fault]
        self.start = self.primary = self.repair = None
        self.video = self.rtx = 0
        self.events = []

    def bind(self, audio, video):
        ids = (audio._ssrc, video._ssrc, video._rtx_ssrc)
        if (self.primary is not None or len(set(ids)) != len(ids) or
                not all(type(x) is int and 0 <= x < 2**32 for x in ids)):
            raise ValueError('Ambiguous stream identity')
        self.primary, self.repair = ids[1:]

    def begin(self, now):
        if self.start is not None or self.primary is None:
            raise ValueError('Loss schedule already active or unbound')
        self.start = now

    def discard(self, now, data):
        if (self.start is None or len(data) < 12 or data[0] >> 6 != 2
                or 192 <= data[1] <= 223):
            return False
        stream = int.from_bytes(data[8:12], 'big')
        if stream != self.primary:
            self.rtx += int(stream == self.repair)
            return False
        self.video += 1
        at = (now - self.start) * 1000
        index = len(self.events)
        if not index or self.events[-1]['removed'] >= self.width:
            if not self.width or index >= len(TIMES) or at < TIMES[index]:
                return False
            self.events.append(dict(due=TIMES[index], first=round(at, 2), removed=0))
        current = self.events[-1]
        current['removed'] += 1
        current['last'] = round(at, 2)
        return True


class ReturnDelay:
    """One bounded FIFO and timer per allocation, no per-packet task."""
    def __init__(self, ms, send):
        self.delay = ms / 1000
        self.send = send
        self.pending = deque()
        self.timer = None
        self.size = self.peak = self.seen = self.sent = self.overflow = 0
        self.minimum = self.maximum = None
        self.closed = False

    def push(self, data):
        if self.closed:
            return
        self.seen += 1
        now = perf_counter()
        if not self.delay:
            self._emit(0, data)
            return
        if self.size + len(data) > 524288 or len(self.pending) >= 512:
            self.overflow += 1
            return
        self.pending.append((now, data))
        self.size += len(data)
        self.peak = max(self.peak, self.size)
        self._schedule()

    def _emit(self, dt, data):
        self.send(data)
        self.sent += 1
        if self.minimum is None or dt < self.minimum:
            self.minimum = dt
        if self.maximum is None or dt > self.maximum:
            self.maximum = dt

    def _schedule(self):
        if self.timer is None and self.pending and not self.closed:
            delay = self.pending[0][0] + self.delay - perf_counter()
            self.timer = asyncio.get_running_loop().call_later(max(0, delay), self._drain)

    def _drain(self):
        self.timer = None
        now = perf_counter()
        while self.pending and self.pending[0][0] + self.delay <= now:
            start, data = self.pending.popleft()
            self.size -= len(data)
            self._emit(now - start, data)
        self._schedule()

    def close(self):
        self.closed = True
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        self.at_close = len(self.pending)
        self.pending.clear()
        self.send = None
        self.size = 0

    def report(self):
        if not self.closed:
            raise ValueError('Delay queue not closed')
        return dict(seen=self.seen, sent=self.sent, overflow=self.overflow, peak=self.peak,
                    remaining=self.at_close, floor_ms=round((self.minimum or 0) * 1000, 2),
                    peak_ms=round((self.maximum or 0) * 1000, 2))


def relay(kind, loss):
    from rtc_lab_turn import LabTurn

    class RecoveryRelay(LabTurn):
        def __init__(self):
            super().__init__(kind)
            self.queue = ReturnDelay(loss.delay, super()._deliver)

        def _from_peer(self, data, address):
            if self.closed or not self.allocated or not self.permission or address != self.target:
                return
            if not loss.discard(perf_counter(), data):
                super()._from_peer(data, address)

        def _deliver(self, payload):
            if self.closed or not self.allocated or not self.permission or not self.target or len(payload) > 16384:
                return
            if loss.start is None:
                super()._deliver(payload)
            else:
                self.queue.push(payload)

        async def __aexit__(self, *args):
            self.queue.close()
            await super().__aexit__(*args)

    return RecoveryRelay()


class RepairTrial:
    def __init__(self, arm, mode, fault):
        if mode not in ('direct', 'udp', 'tcp', 'rate_only', 'weak') or (
                mode == 'direct' and fault != 'clean'):
            raise ValueError('Invalid private route')
        self.budget = ARMS[arm]
        self.mode = mode
        self.fault = fault
        self.loss = Loss(fault)
        self.proxy = None

    def validate(self, args):
        if (args.mode != self.mode or args.duration != 20 or args.arm != 'slice' or
                args.profile or not args.card or getattr(args, 'gap', None)):
            raise ValueError('Only the isolated 20s card is eligible')

    def create(self, kind):
        if self.proxy is not None or kind != ('udp' if self.mode == 'udp' else 'tcp') or self.mode == 'direct':
            raise ValueError('Unexpected relay')
        self.proxy = relay(kind, self.loss)
        return self.proxy

    def install(self, pc, video, attach):
        attach(pc, video, 'slice', budget=self.budget)

    def end_sample(self):
        """Optional trace boundary, before releasing the peer."""

    def report(self):
        loss = self.loss
        return dict(budget=self.budget, fault=self.fault, video=loss.video, rtx=loss.rtx,
                    events=loss.events, feedback=self.proxy.queue.report() if self.proxy else None)
