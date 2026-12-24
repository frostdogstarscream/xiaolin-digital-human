import asyncio
from collections import Counter
from pathlib import Path
import tempfile
from types import SimpleNamespace as Obj
import unittest

from rtc_transport import RelayEncoder, TransportPolicy, VideoPacer, relay_only_offer
from video_policy import VideoPreparation


class RelayStartTests(unittest.IsolatedAsyncioTestCase):
    def test_only_approved_isolated_trial_combination(self):
        env = dict(AVATAR_RTC_TRIAL='b3', AVATAR_RTC_SLICE='1', AVATAR_RTC_RELAY_START='5m')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def resolve(studio=True, **extra):
                return TransportPolicy.resolve(bundle_host=None, studio=studio, root=root,
                                               env={**env, **extra}).summary()
            self.assertNotIn('relay_start', resolve())
            (root/'.validating').touch()
            self.assertEqual(resolve()['relay_start'], '5m')
            self.assertNotIn('relay_start', resolve(False))
            self.assertNotIn('relay_start', resolve(AVATAR_RTC_TRIAL='stable'))
            self.assertNotIn('relay_start', resolve(AVATAR_RTC_RELAY_START=''))
            for name in ('SMALL', 'YIELD', 'BUFFER', 'TX_TRACE', 'RELAY_START', 'SLICE'):
                with self.assertRaises(ValueError):
                    resolve(**{'AVATAR_RTC_'+name: '0' if name=='SLICE' else '1'})
            (root/'activated.json').touch()
            self.assertNotIn('relay_start', resolve())

    def test_never_infer_tcp_from_a_relay_or_ignore_direct_candidates(self):
        row = 'a=candidate:1 1 udp 65536 192.0.2.1 12345 typ relay raddr 0.0.0.0 rport 0'
        self.assertTrue(relay_only_offer(row+'\r\n'+row))
        for other in ('', 'a=candidate:4', row.replace('relay','srflx'), row.replace('relay','host')):
            self.assertFalse(relay_only_offer(other))
            if other:
                self.assertFalse(relay_only_offer(row+'\n'+other))

    def test_native_feedback_has_priority_even_when_equal_to_hint(self):
        for bps in (2_000_000,5_000_000,11_500_000):
            enc = RelayEncoder.wrap(Obj(target_bitrate=8_000_000))
            enc.begin()
            self.assertEqual(enc.target_bitrate,5_000_000)
            enc.sent()
            enc.target_bitrate = bps
            for _ in range(100):
                enc.sent()
            enc.release(3)
            self.assertEqual((enc.frames, enc.reason, enc.target_bitrate),(1,1,bps))
        low = Obj(target_bitrate=4_000_000)
        self.assertIs(RelayEncoder.wrap(low),low)

    async def test_wrapped_preparation_retains_ownership_and_delegates_encode_pack(self):
        p = VideoPreparation(Counter())
        base = Obj(target_bitrate=8_000_000, encode=lambda *a:a, pack=lambda x:x)
        p._open = lambda: base
        v = Obj(sender=Obj(_RTCRtpSender__started=False,_RTCRtpSender__encoder=None),
                _codecs=[Obj(mimeType='video/H264')])
        p.start(asyncio.create_task)
        await p.bind(v,wrap=RelayEncoder.wrap)
        enc = getattr(v.sender,p.SLOT)
        self.assertIs(enc.inner,base)
        self.assertEqual(enc.encode(17,True), (17,True))
        self.assertEqual(enc.pack(37),37)
        self.assertEqual(enc.target_bitrate,8_000_000)
        p.release_unused(v.sender)
        self.assertIsNone(getattr(v.sender,p.SLOT))

    async def test_budget_disarms_at_frame_50_or_earlier_on_udp_and_teardown(self):
        async def encode(codec):
            return Obj(payloads=[b'one']) if codec else None
        async def send(packet):
            return len(packet)
        for route, count, reason in [(3,52,2),(1,4,3),(2,8,3),(None,12,3)]:
            pc = Obj()
            enc = RelayEncoder.wrap(Obj(target_bitrate=8_000_000))
            sender = Obj(_RTCRtpSender__encoder=enc, _ssrc=11, _next_encoded_frame=encode,
                         transport=Obj(_send_rtp=send))
            VideoPacer.install(pc,sender,smooth=True,fine=True,slice_tcp=True,startup=True)
            self.assertEqual(enc.target_bitrate,5_000_000)
            pacer = pc.video_pacer
            self.assertIsNone(await sender._next_encoded_frame(None))
            for i in range(count):
                await sender._next_encoded_frame('H264')
                packet = b'\x80\x60\x00\x00'+i.to_bytes(4,'big')+b'\x00\x00\x00\x0b'+b'abc'
                self.assertEqual(await sender.transport._send_rtp(packet),15)
                if i==2:
                    pacer.snapshot()
            row = pacer.snapshot()
            self.assertEqual(row['relay_start_frames'],min(count,50))
            self.assertEqual(row['initial_video_bytes'],min(count,50)*15)
            if route is not None:
                pacer.observe_path({'route_id':route})
                self.assertEqual(pacer.snapshot()['relay_start_exit'],reason)
            pacer.detach(pc)
            self.assertEqual((enc.target_bitrate,enc.reason), (8_000_000,reason))
            self.assertIs(sender._next_encoded_frame,encode)
            self.assertIs(sender.transport._send_rtp,send)
