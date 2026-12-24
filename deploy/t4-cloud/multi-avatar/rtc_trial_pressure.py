"""Bounded, flow-local receiver measurements for the 4090 loopback shaper.

The unmodified control uses asyncio's 64 KiB low-water mark. Only the lab
reader may request a larger limit. Do not tune the system TCP receive buffer,
the TURN server, the browser, or the transfer rate. No datagrams are exported.
"""
import asyncio
import time

if 'TurnFrames' not in globals():  # also concatenated after rtc_trial_sequences on the test machine
    from rtc_trial_sequences import TurnFrames


LIMITS = (65536,524288)
MAX_POINTS = 4096


class PressureReader(asyncio.StreamReader):
    """Observe actual pause transitions, not a pause inferred from buffer size."""

    def __init__(self, limit, clock=time.perf_counter):
        if type(limit) is not int or limit not in LIMITS:
            raise ValueError('Unknown receiver limit')
        super().__init__(limit=limit)
        if not hasattr(self,'_buffer') or not hasattr(self,'_paused'):
            raise RuntimeError('StreamReader pressure diagnostics unavailable')
        self.clock=clock
        self.started=clock()
        self.headers=TurnFrames()
        self.points=[]
        self.inbound=self.readout=self.high=0
        self.stops=self.gaps=self.overflow=0
        self.ended=False
        self.stopped_at=self.first_gap=None
        self.stopped_seconds=self.longest=0.
        self.next_at=.1
        self.invalid=False

    def feed_data(self, data):
        if self.ended:
            return
        before=self._paused
        super().feed_data(data)
        self.inbound+=len(data)
        self.high=max(self.high,len(self._buffer))
        now=self.clock()-self.started
        if not before and self._paused:
            self.stops+=1
            self.stopped_at=now
        if not self.invalid:
            try:
                self.headers.feed(data)
            except ValueError:
                self.invalid=True
                self.headers.buffer.clear()
        gaps=sum(c.missing for c in self.headers.streams.values())
        if gaps>self.gaps and self.first_gap is None:
            self.first_gap=now
        self.sample(now,before!=self._paused or gaps!=self.gaps)
        self.gaps=gaps

    async def read(self, n=-1):
        # Only the existing 16 KiB shaper read uses this connector.
        if n<=0:
            raise ValueError('Bounded read required')
        data=await super().read(n)
        self.readout+=len(data)
        now=self.clock()-self.started
        resumed=self.stopped_at is not None and not self._paused
        if resumed:
            duration=now-self.stopped_at
            self.stopped_seconds+=duration
            self.longest=max(self.longest,duration)
            self.stopped_at=None
        self.sample(now,resumed)
        return data

    def sample(self, now, force):
        if not force and now<self.next_at:
            return
        if len(self.points)>=MAX_POINTS:
            self.overflow+=1
            return
        if now>=self.next_at:
            self.next_at=now+.1
        streams=self.headers.streams.values()
        self.points.append([round(now*1000),self.inbound,self.readout,len(self._buffer),
                            int(self._paused),self.stops,sum(c.packets for c in streams),
                            sum(c.missing for c in streams),sum(c.late for c in streams)])

    def report(self):
        # Time spent after the browser closes cannot be called link congestion.
        # Keep an unmatched pause censored and report completed intervals only.
        self.ended=True
        return dict(limit=self._limit, high=self.high, inbound=self.inbound, readout=self.readout,
                    stops=self.stops, stopped_ms=round(1000*self.stopped_seconds),
                    longest_ms=round(1000*self.longest), pending=int(self.stopped_at is not None),
                    first_gap_ms=None if self.first_gap is None else round(1000*self.first_gap),
                    missing=self.gaps, invalid=int(self.invalid), overflow=self.overflow,
                    points=self.points.copy())


class PressureConnector:
    """The receiver watermark is fixed for the lifetime of each accepted TCP flow."""

    def __init__(self):
        self._limit=None

    def select(self,limit):
        if type(limit) is not int or limit not in LIMITS:
            raise ValueError('Invalid control')
        self._limit=limit

    async def __call__(self,host,port):
        reader=PressureReader(self._limit)
        loop=asyncio.get_running_loop()
        protocol=asyncio.StreamReaderProtocol(reader)
        transport,_=await loop.create_connection(lambda:protocol,host,port)
        return reader,asyncio.StreamWriter(transport,protocol,reader,loop)
