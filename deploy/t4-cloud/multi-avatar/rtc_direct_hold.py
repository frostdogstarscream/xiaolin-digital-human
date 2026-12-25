"""Timing control for a single connected IPv4 loopback media pair only."""
import asyncio
from time import perf_counter
from unittest.mock import patch

from rtc_gap_shape import HoldQueue,PROFILES


class DirectHold:
    """Hold the encrypted outgoing datagrams. Never change host or port."""
    def __init__(self,pair,name,offset):
        if (name not in PROFILES or offset not in (0,650) or
                pair.local_addr[0]!='127.0.0.1' or pair.remote_addr[0]!='127.0.0.1'):
            raise ValueError('Private test pair required')
        self.proto=pair.protocol
        self.peer=pair.remote_addr
        self.transport=self.proto.transport
        if self.transport.get_extra_info('sockname')!=pair.local_addr:
            raise ValueError('Wrong local media transport')
        self.offset=offset
        self.queue=HoldQueue(name,self._deliver)
        self.queue.plan=tuple(t+offset for t in self.queue.plan)
        self.submitted=self.delivered=0
        self.timer=None
        self.binding=None
        self.fault=False

    def start(self):
        if self.binding is not None:
            raise RuntimeError('Already started')
        self.loop=asyncio.get_running_loop()
        self.queue.arm(perf_counter())
        binding=patch.object(self.proto,'send_data',self._submit)
        binding.start()
        self.binding=binding

    async def _submit(self,data,addr):
        if (not self.binding or addr!=self.peer or self.transport is not self.proto.transport or
                self.transport.is_closing() or asyncio.get_running_loop() is not self.loop):
            self.fault=True
            raise ValueError('Test path changed')
        self.submitted+=1
        self.queue.submit(perf_counter(),data,addr)
        self._schedule()

    def _schedule(self):
        if self.timer is None and self.queue.q:
            self.timer=self.loop.call_later(max(0,self.queue.due-perf_counter()),self._drain)

    def _drain(self):
        self.timer=None
        try:
            self.queue.flush(perf_counter())
            self._schedule()
        except Exception:
            self.fault=True
            raise

    def _deliver(self,data,addr):
        if (not self.binding or addr!=self.peer or self.transport is not self.proto.transport or
                self.transport.is_closing() or self.fault):
            self.fault=True
            raise ValueError('Test transport unavailable')
        self.transport.sendto(data,addr)
        self.delivered+=1

    def stop(self):
        if self.timer:
            self.timer.cancel()
            self.timer=None
        if self.binding:
            self.binding.stop()
            self.binding=None

    def report(self):
        if (self.binding or self.timer or self.fault or self.queue.seen!=self.submitted or
                self.delivered!=self.submitted or self.delivered==0):
            raise ValueError('Invalid egress')
        return self.queue.report(),dict(offset=self.offset,submitted=self.submitted,
                                        sent=self.delivered,detached=True)
