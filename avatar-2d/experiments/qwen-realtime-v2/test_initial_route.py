"""Exercise only the temporary first-report branch, never a remote peer."""
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from rtc_transport import InitialRoute, TransportPolicy, VideoPacer, accept_initial_route


class InitialPaths(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.time = 0.
        self.stream = []

        async def send(packet):
            self.stream.append((packet,self.time))

        async def advance(seconds):
            self.time += seconds

        self.p = VideoPacer(send,9,lambda:self.time,advance,enabled=True,smooth=True)
        self.p.slice_tcp = self.p.fine = True
        self.p.packet_count = 36
        self.p.initial_route = InitialRoute("early")
        self.pc = SimpleNamespace(video_pacer=self.p,connectionState="connected")
        self.s = SimpleNamespace(pc=self.pc,acceptance=True,closed=False,id="this",
                                   gateway=SimpleNamespace())
        self.s.gateway.owner = self.s

    def accept(self,route=3,remote="127.0.0.1",origin="https://127.0.0.1:6445",**changes):
        msg = dict(type="initial_route",session=self.s.id,route=route)
        return accept_initial_route(self.s,remote,origin,{**msg,**changes})

    async def frame(self,idx):
        packets = [struct.pack("!BBHII",128,96,i,1800*idx,9) for i in range(36)]
        start = self.time
        for packet in packets:
            await self.p(packet)
        self.assertEqual([x[0] for x in self.stream[-36:]],packets)
        self.assertLessEqual(self.time-start,.01401)
        return self.time-start

    def test_policy_isolation(self):
        with TemporaryDirectory() as td:
            root=Path(td)
            values = dict(AVATAR_RTC_TRIAL="b3",AVATAR_RTC_SLICE="1",AVATAR_RTC_INITIAL_ROUTE="early")
            def policy(**more):
                return TransportPolicy.resolve(root=root,bundle_host=None,studio=True,env={**values,**more})
            self.assertNotIn("initial_route",policy().summary())
            (root/".validating").touch()
            self.assertEqual(policy().summary()["initial_route"],"early")
            self.assertEqual(policy(AVATAR_RTC_INITIAL_ROUTE="observe").initial_route,"observe")
            self.assertNotIn("initial_route",policy(AVATAR_RTC_TRIAL="combo").summary())
            for k,v in [("INITIAL_ROUTE","tcp"),("SLICE","0"),("REPAIR_BUDGET","observe"),
                        ("TX_TRACE","1"),("BUFFER","1"),("REPAIR_METER","1"),("MEDIA_CLOCK","1"),
                        ("RELAY_RECOVERY","1"),("RELAY_START","5m"),("SMALL","1"),("YIELD","1")]:
                with self.subTest(key=k),self.assertRaises(ValueError):
                    policy(**{"AVATAR_RTC_"+k:v})
            (root/"activated.json").touch()
            self.assertNotIn("initial_route",policy().summary())

    async def test_early_slice_ends_with_feedback_even_when_path_unknown(self):
        self.assertTrue(self.accept())
        self.assertFalse(self.accept(1))
        before = await self.frame(1)
        state = self.p.snapshot()
        self.assertEqual(state["initial_route"],3)
        self.assertEqual(state["initial_applied"],1)
        self.assertEqual(state["tcp_sliced_frames"],1)
        self.p.observe_path({})
        self.assertFalse(self.accept())
        self.time = .02
        self.assertLess(await self.frame(2),before)
        self.assertEqual(self.p.snapshot()["tcp_sliced_frames"],0)
        self.p.observe_path(dict(route_id=3))
        self.time = .04
        await self.frame(3)
        self.assertEqual(self.p.snapshot()["tcp_sliced_frames"],1)

    async def test_no_feedback_expiry_and_no_late_switch(self):
        self.assertTrue(self.accept())
        self.time = 1.2
        await self.frame(2)
        self.assertEqual(self.p.snapshot()["tcp_sliced_frames"],0)
        self.assertFalse(self.accept())

    async def test_direct_udp_and_control_preserve_normal_pacing(self):
        for route,mode in [(1,"early"),(2,"early"),(3,"observe")]:
            self.p.initial_route = InitialRoute(mode)
            self.assertTrue(self.accept(route))
            await self.frame(route)
            self.assertEqual(self.p.snapshot()["tcp_sliced_frames"],0)
            self.assertEqual(self.p.tcp_until,0.)
            self.time = route*.02

    async def test_only_original_video_packets(self):
        self.assertTrue(self.accept())
        for pt,ssrc in [(111,1),(96,8),(200,9)]:
            packet=struct.pack("!BBHII",128,pt,0,1800,ssrc)
            await self.p(packet)
            self.assertEqual(self.stream[-1],(packet,0.))
        self.assertEqual(self.p.initial_frames,0)
        self.assertEqual(self.p.snapshot()["tcp_sliced_frames"],0)

    def test_current_session_only(self):
        for invalid in (dict(session='old'),dict(remote='other'),dict(origin='https://example.test'),
                        dict(extra=True),dict(type='other')):
            self.assertFalse(self.accept(**invalid))
        for route in (True,0,3.0,4,"3",None):
            self.assertFalse(self.accept(route))
        for obj,key,val in [(self.s,'closed',True),(self.s,'acceptance',False),
                            (self.s.gateway,'owner',None),(self.pc,'connectionState','failed'),
                            (self.p,'slice_tcp',False),(self.p,'initial_frames',40)]:
            old=getattr(obj,key)
            setattr(obj,key,val)
            self.assertFalse(self.accept())
            setattr(obj,key,old)
        self.assertEqual(self.p.tcp_until,0.)
        self.p.observe_path({"route_id":1})
        self.assertFalse(self.accept())

    def test_detach_drops_hint(self):
        self.assertTrue(self.accept())
        self.p.detach(self.pc)
        self.assertFalse(self.accept())
        self.assertEqual(self.p.tcp_until,0.)
        self.assertNotIn("initial_route",self.p.snapshot())


if __name__ == "__main__":
    unittest.main()
