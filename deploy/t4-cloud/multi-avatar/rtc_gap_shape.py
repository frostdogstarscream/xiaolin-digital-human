"""Bounded, one-way holds for our private UDP lab only. No external destination."""
import asyncio
from collections import deque
from time import perf_counter

from rtc_lab_turn import LabTurn


from rtc_gap_pattern import PROFILES,HOLD,DRAIN,BURST,LIMIT


class HoldQueue:
    """FIFO of validated local packets, with one timer and a hard size limit."""
    def __init__(self,profile,deliver):
        self.plan=PROFILES[profile]
        self.events=[]
        self.deliver=deliver
        self.start=None
        self.q=deque()
        self.pending=0
        self.failed=False
        self.due=0
        self.seen=self.released=0

    def arm(self,now):
        if self.start is not None:
            raise ValueError('Already armed')
        self.start=now

    def _fault(self):
        self.failed=True
        self.q.clear()
        self.pending=0
        raise ValueError('Invalid hold queue')

    def _release(self,data,address):
        self.deliver(data,address)
        self.released+=1

    def submit(self,now,data,address):
        if self.failed:
            return
        self.seen+=1
        if self.start is None:
            self._release(data,address)
            return
        at=round((now-self.start)*1000,3)
        i=len(self.events)
        if i<len(self.plan) and at>=self.plan[i]:
            if self.q or at>=self.plan[i]+HOLD:
                self._fault()
            self.due=self.start+(self.plan[i]+HOLD)/1000
            self.events.append(dict(at=self.plan[i],first=at,flushed=None,done=None,
                                    held=0,drained=0,peak=0,batches=0,max_batch=0))
        elif not self.q:
            self._release(data,address)
            return
        if not 0<len(data)<=16384 or self.pending+len(data)>LIMIT or len(self.q)>=4096:
            self._fault()
        self.q.append((data,address))
        self.pending+=len(data)
        event=self.events[-1]
        event['peak']=max(event['peak'],self.pending)
        event['held']+=1

    def flush(self,now):
        if not self.q or self.failed or now<self.due:
            return
        event=self.events[-1]
        at=round((now-self.start)*1000,3)
        if event['flushed'] is None:
            event['flushed']=at
        # Allow a bounded catch-up after coarse platform timers. Each
        # callback releases at most BURST bytes, in their original order.
        used=0
        while self.q and used+len(self.q[0][0])<=BURST:
            data,address=self.q.popleft()
            used+=len(data)
            self.pending-=len(data)
            self._release(data,address)
            event['drained']+=1
        self.due=max(now-.012,self.due)+used/DRAIN
        event['batches']+=1
        event['max_batch']=max(used,event['max_batch'])
        if not self.q:
            event['done']=at

    def report(self):
        if (self.failed or self.q or self.start is None or self.pending or
                len(self.events)!=len(self.plan) or self.released!=self.seen):
            self._fault()
        return dict(seen=self.seen,delivered=self.released,pending=self.pending,events=self.events)


class GapRelay(LabTurn):
    """Hold only the peer-to-client leg after the original peer check."""
    def __init__(self,profile):
        super().__init__('udp')
        self.queue=HoldQueue(profile,super()._from_peer)
        self.timer=None

    def begin(self):
        self.queue.arm(perf_counter())

    def _schedule(self,loop):
        if self.timer is None and self.queue.q:
            self.timer=loop.call_later(max(0,self.queue.due-perf_counter()),self._drain)

    def _drain(self):
        self.timer=None
        loop=asyncio.get_running_loop()
        self.queue.flush(perf_counter())
        self._schedule(loop)

    def _from_peer(self,data,address):
        if self.closed or not self.allocated or not self.permission or address!=self.target:
            return
        loop=asyncio.get_running_loop()
        self.queue.submit(perf_counter(),data,address)
        self._schedule(loop)

    async def __aexit__(self,*exc):
        if self.timer:
            self.timer.cancel()
            self.timer=None
        await super().__aexit__(*exc)
