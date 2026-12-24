"""Read one pre-verified network interface at 1 Hz, without packets or other interface names."""
import math
import threading
import time


COUNTERS=('bytes_recv','bytes_sent','packets_recv','packets_sent','errin','errout','dropin','dropout')
LIMIT=8200


def wall_ms():
    return time.time_ns()//1000000


def numeric(value):
    return type(value) is int and 0<=value<2**64


class NicObserver:
    limit=LIMIT

    def __init__(self,read):
        self.read=read
        self.stop=threading.Event()
        self.rows=[]
        self.thread=threading.Thread(target=self._collect,daemon=True)

    @staticmethod
    def wlan():
        import psutil
        def read():
            return psutil.net_io_counters(pernic=True,nowrap=False)['WLAN']
        observer=NicObserver(read)
        observer.thread.start()
        return observer

    def sample(self):
        if len(self.rows)>=self.limit:
            return
        start=wall_ms()
        values=()
        try:
            report=self.read()
            fields=tuple(getattr(report,k) for k in COUNTERS)
            if all(numeric(v) for v in fields):
                values=fields
        except (KeyError,OSError,AttributeError,RuntimeError):
            pass
        self.rows.append([start,wall_ms(),*values])

    def _collect(self):
        scheduled=time.monotonic()
        while not self.stop.is_set() and len(self.rows)<self.limit:
            self.sample()
            now=time.monotonic()
            scheduled+=1+max(0,math.floor(now-scheduled))
            if self.stop.wait(max(0,scheduled-time.monotonic())):
                break

    def finish(self):
        self.stop.set()
        self.thread.join(timeout=1)
        return list(self.rows)


def offset_bounds(probes):
    """A clock reading on a remote machine occurred between two local timestamps."""
    if not probes:
        raise ValueError('No cross-clock readings')
    bounds=[]
    for a,b,c in probes:
        if not all(numeric(v) for v in (a,b,c)) or c<a:
            raise ValueError('Invalid clock reading')
        bounds.append((b-c-1,b-a+1))
    lo=max(pair[0] for pair in bounds)
    hi=min(pair[1] for pair in bounds)
    if lo>hi:
        raise ValueError('Clock changed during probes')
    return lo,hi


def clock_interval(readings):
    """Use both end observations to estimate the server-minus-client shift.

    Intermediate wall clock jumps are not ruled out. Never infer packet ordering.
    """
    edges=[]
    for end in ('before','after'):
        s,t=offset_bounds(readings[end]['server'])
        a,b=offset_bounds(readings[end]['receiver'])
        edges.append((s-b,t-a))
    lo=min(pair[0] for pair in edges)
    hi=max(pair[1] for pair in edges)
    return dict(before_ms=edges[0],after_ms=edges[1],offset_ms=round((lo+hi)/2),
                uncertainty_ms=math.ceil((hi-lo)/2))


def deltas(samples):
    """Export interval deltas only. A missing or reset counter invalidates the adjacent interval."""
    if len(samples)>LIMIT:
        raise ValueError('Too many network samples')
    result=[]
    prev=None
    last=-1
    for row in samples:
        if (not isinstance(row,list) or len(row) not in (2,2+len(COUNTERS))
                or not all(numeric(x) for x in row)):
            raise ValueError('Invalid network counters')
        start,end,*values=row
        if start<=last or end<start:
            raise ValueError('Clock discontinuity')
        last=end
        stamp=(start+end)//2
        current=(stamp,values) if values and end-start<=150 else None
        if prev and current:
            dt=stamp-prev[0]
            diffs=[b-a for a,b in zip(prev[1],values)]
            if 500<=dt<=1800 and min(diffs)>=0:
                result.append(dict(receiver_ms=stamp,dt_ms=dt,**dict(zip(COUNTERS,diffs))))
        prev=current
    return result
