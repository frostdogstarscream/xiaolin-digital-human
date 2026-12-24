"""Short 4090 experiment. No address, SSID, packets or interface settings."""
import math
import time

if 'NicObserver' not in globals():
    from rtc_nic_probe import NicObserver

FAST_LIMIT=13200


class DeviceSampler(NicObserver):
    limit=FAST_LIMIT

    def __init__(self,read,interval_ms):
        super().__init__(read)
        if type(interval_ms) is not int or interval_ms not in (50,1000):
            raise ValueError('Use an approved sampling period')
        self.interval_ms=interval_ms

    @classmethod
    def start(cls,interval_ms):
        import psutil
        def read():
            return psutil.net_io_counters(pernic=True,nowrap=False)['WLAN']
        observer=cls(read,interval_ms)
        observer.thread.start()
        return observer

    def _collect(self):
        # Never try to catch up by issuing multiple probes back-to-back.
        every=self.interval_ms/1000
        scheduled=time.monotonic()
        while not self.stop.is_set() and len(self.rows)<self.limit:
            self.sample()
            elapsed=time.monotonic()-scheduled
            scheduled+=every*(1+max(0,math.floor(elapsed/every)))
            if self.stop.wait(max(0,scheduled-time.monotonic())):
                break

    def result(self):
        rows=self.finish()
        return dict(interval_ms=self.interval_ms,full=len(rows)==self.limit,stopped=not self.thread.is_alive(),
                    samples=rows)
