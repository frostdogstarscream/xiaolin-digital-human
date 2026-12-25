"""Bounded, per-flow RTP marker timing for the disposable 4090 TURN/TCP lab.

No media, addresses, sequence origins or SSRCs are exported. The masked media
phase is for short, private equality joins with the browser only.
"""

import asyncio
from collections import deque
import time

if "PressureReader" not in globals():  # The console concatenates sealed lab files.
    from rtc_trial_pressure import PressureReader
    from rtc_trial_sequences import SequenceCounts


class MarkerHeaders:
    LIMIT = 8192

    def __init__(self):
        self.buffer = bytearray()
        self.streams = {}
        self.ids = {}
        self.rows = []
        self.waiting = deque()
        self.remaining = self.offset = self.skipped = self.overflow = 0
        self.arrival = self.pauses = 0
        self.max_retain = 0
        self.need = 4
        self.media = False

    def _complete(self):
        b = self.buffer
        if self.media and b[4] >> 6 == 2 and not 192 <= b[5] <= 223:
            stream = bytes(b[12:16])
            if stream not in self.streams:
                if len(self.streams) >= 16:
                    raise ValueError("Too many RTP streams")
                self.ids[stream] = len(self.ids)
                self.streams[stream] = SequenceCounts()
            counts = self.streams[stream]
            counts.observe(int.from_bytes(b[6:8], "big"), int.from_bytes(b[2:4], "big"))
            if b[5] & 0x80:
                if len(self.rows) >= self.LIMIT:
                    self.overflow += 1
                else:
                    phase = int.from_bytes(b[9:12], "big")
                    self.waiting.append(len(self.rows))
                    self.rows.append(
                        [
                            self.ids[stream],
                            phase,
                            self.arrival,
                            None,
                            None,
                            self.pauses,
                            counts.missing,
                            counts.late,
                            self.offset,
                        ]
                    )
        else:
            self.skipped += 1
        self.buffer.clear()
        self.need = 4
        self.media = False

    def feed(self, data):
        i = 0
        # Retain at most the fixed TURN and RTP headers, also across short reads.
        while i < len(data):
            if len(self.buffer) < self.need:
                n = min(self.need - len(self.buffer), len(data) - i)
                self.buffer.extend(data[i : i + n])
                self.max_retain = max(self.max_retain, len(self.buffer))
                i += n
                self.offset += n
                if len(self.buffer) < self.need:
                    return
                if self.need == 4:
                    kind = self.buffer[0] >> 6
                    if kind not in (0, 1):
                        raise ValueError("Unexpected TURN frame")
                    length = int.from_bytes(self.buffer[2:4], "big")
                    self.media = kind == 1 and length >= 12
                    self.need = 16 if self.media else 4
                    self.remaining = (4 if kind else 20) + ((length + 3) // 4) * 4 - self.need
                    if self.media:
                        continue
            n = min(self.remaining, len(data) - i)
            i += n
            self.offset += n
            self.remaining -= n
            if not self.remaining:
                self._complete()

    def submitted(self, offset, read, sent):
        while self.waiting and self.rows[self.waiting[0]][8] <= offset:
            index = self.waiting.popleft()
            self.rows[index][3:5] = [read, sent]


class MarkerReader(PressureReader):
    def __init__(self, clock=time.perf_counter):
        super().__init__(65536, clock)
        self.headers = MarkerHeaders()
        self.read_mark = None

    def _us(self, when):
        return round((when - self.started) * 1000000)

    def feed_data(self, data):
        if self.ended:
            return
        start = len(self.headers.rows)
        self.headers.arrival = self._us(self.clock())
        self.headers.pauses = self.stops
        super().feed_data(data)
        if self.headers.pauses != self.stops:
            for i in range(start, len(self.headers.rows)):
                self.headers.rows[i][5] = self.stops

    async def read(self, n=-1):
        data = await super().read(n)
        self.read_mark = self._us(self.clock()) if data else None
        return data

    def local_write(self, now):
        if self.read_mark is None:
            self.invalid = True
            return
        self.headers.submitted(self.readout, self.read_mark, self._us(now))
        self.read_mark = None

    def report(self):
        result = super().report()
        result["markers"] = dict(
            version=1,
            overflow=self.headers.overflow,
            pending=len(self.headers.waiting),
            rows=self.headers.rows.copy(),
        )
        return result


class MarkerConnector:
    def __init__(self):
        self.tracked = None

    def select(self, flag):
        if type(flag) is not int or flag not in (0, 1):
            raise ValueError("Unknown marker treatment")
        self.tracked = flag

    async def __call__(self, host, port):
        if self.tracked is None:
            raise ValueError("Unassigned observation")
        reader = MarkerReader() if self.tracked else PressureReader(65536)
        loop = asyncio.get_running_loop()
        protocol = asyncio.StreamReaderProtocol(reader)
        transport, _ = await loop.create_connection(lambda: protocol, host, port)
        return reader, asyncio.StreamWriter(transport, protocol, reader, loop)
