"""Loopback injection safeguards, using only an in-memory datagram sink."""
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch

from rtc_direct_hold import DirectHold


class Endpoint:
    def __init__(self):
        self.sent=[]
        self.closing=False
        self.address=('127.0.0.1',11001)

    def sendto(self,payload,addr):
        self.sent.append((payload,addr))

    def is_closing(self):
        return self.closing

    def get_extra_info(self,name):
        if name!='sockname':
            raise AssertionError
        return self.address


class Direct(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.socket=Endpoint()
        self.send=AsyncMock()
        self.proto=SimpleNamespace(transport=self.socket,send_data=self.send)
        self.target=('127.0.0.1',11002)
        self.pair=SimpleNamespace(local_addr=self.socket.address,remote_addr=self.target,protocol=self.proto)

    async def test_delayed_window_and_release(self):
        for shift in (0,650):
            test=DirectHold(self.pair,'once',shift)
            self.socket.sent.clear()
            with patch('rtc_direct_hold.perf_counter') as clock:
                clock.return_value=100
                test.start()
                self.addCleanup(test.stop)
                with self.assertRaises(RuntimeError):
                    test.start()
                await self.proto.send_data(b'early',self.target)
                clock.return_value=103.19+shift/1000
                await self.proto.send_data(b'first',self.target)
                await self.proto.send_data(b'second',self.target)
                self.assertEqual(self.socket.sent,[(b'early',self.target)])
                with self.assertRaises(ValueError):
                    test.report()
                clock.return_value+=.249
                test.timer.cancel()
                test._drain()
                self.assertEqual(self.socket.sent,[(x,self.target) for x in (b'early',b'first',b'second')])
                test.stop()
                test.stop()
                self.assertIs(self.proto.send_data,self.send)
                counts,out=test.report()
                self.assertEqual(counts['events'][0]['at'],3180+shift)
                self.assertEqual(out,dict(offset=shift,submitted=3,sent=3,detached=True))

    async def test_no_remote_or_new_destination(self):
        for side in ('local_addr','remote_addr'):
            pair=SimpleNamespace(**dict(vars(self.pair),**{side:('192.0.2.1',11001)}))
            with self.assertRaises(ValueError):
                DirectHold(pair,'clean',0)
        with self.assertRaises(ValueError):
            DirectHold(self.pair,'clean',1)
        with self.assertRaises(ValueError):
            DirectHold(self.pair,'other',0)
        test=DirectHold(self.pair,'clean',0)
        test.start()
        self.addCleanup(test.stop)
        with self.assertRaises(ValueError):
            await self.proto.send_data(b'no',('127.0.0.1',12001))
        test.stop()
        with self.assertRaises(ValueError):
            test.report()
        self.assertEqual(self.socket.sent,[])

    async def test_close_cancels_pending_and_disqualifies_unfinished_trial(self):
        with patch('rtc_direct_hold.perf_counter')as clock:
            clock.return_value=0
            test=DirectHold(self.pair,'cluster',0)
            test.start()
            self.addCleanup(test.stop)
            clock.return_value=3.23
            await self.proto.send_data(b'stale',self.target)
            timer=test.timer
            test.stop()
            self.assertTrue(timer.cancelled())
            self.assertIs(self.proto.send_data,self.send)
            with self.assertRaises(ValueError):
                test.report()
            self.assertEqual(self.socket.sent,[])

    async def test_transport_replacement_or_loss_cannot_be_reported_as_success(self):
        for change in (True,False):
            self.proto.transport=self.socket
            self.socket.closing=False
            test=DirectHold(self.pair,'clean',0)
            test.start()
            self.addCleanup(test.stop)
            await self.proto.send_data(b'first',self.target)
            if change:
                self.proto.transport=Endpoint()
            else:
                self.socket.closing=True
            with self.assertRaises(ValueError):
                await self.proto.send_data(b'second',self.target)
            test.stop()
            with self.assertRaises(ValueError):
                test.report()
