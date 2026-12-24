import asyncio
from collections import Counter
from fractions import Fraction
from pathlib import Path
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock

from rtc_transport import EncoderRates, TransportPolicy, VideoPacer
from video_policy import VideoPreparation


class EncoderRateTests(unittest.IsolatedAsyncioTestCase):
    def test_explicit_isolated_observation(self):
        env = dict(AVATAR_RTC_TRIAL='b3', AVATAR_RTC_SLICE='1', AVATAR_RTC_RATE_METER='1')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def summary(studio=True, **kw):
                return TransportPolicy.resolve(bundle_host=None, studio=studio,
                    env={**env, **kw}, root=root).summary()

            self.assertNotIn('rate_meter', summary())
            (root/'.validating').touch()
            self.assertTrue(summary()['rate_meter'])
            for value in (summary(False),summary(AVATAR_RTC_TRIAL='stable'),summary(AVATAR_RTC_RATE_METER='')):
                self.assertNotIn('rate_meter',value)
            for key,value in (('MAIN','6800'),('RELAY_START','5m'),('YIELD','1'),('SMALL','1'),
                              ('RATE_METER','2'),('BUFFER','1'),('SLICE','0'),('TX_TRACE','1'),
                              ('RELAY_RECOVERY','1'),('REPAIR_METER','1')):
                with self.assertRaises(ValueError):
                    summary(**{'AVATAR_RTC_'+key:value})
            (root/'activated.json').touch()
            self.assertNotIn('rate_meter', summary())

    def test_only_counters_and_real_results(self):
        returned = ([b'test', b'x'], 250)
        base = Obj(codec=Obj(bit_rate=8_000_000), target_bitrate=8_000_000,
                   encode=Mock(return_value=returned), pack=Mock(return_value=returned))
        stream = EncoderRates(base, iter([0,1000,2000,3000,4000,5000]).__next__)
        stream.target_bitrate = 510000
        self.assertEqual(base.target_bitrate,510000)
        self.assertEqual(base.codec.bit_rate,8_000_000)
        frame = object()
        self.assertIs(stream.encode(frame,force_keyframe=True),returned)
        base.encode.assert_called_once_with(frame,force_keyframe=True)
        self.assertIs(stream.pack(frame),returned)
        base.pack.assert_called_once_with(frame)
        row = stream.snapshot()
        self.assertEqual((row['rate_input'],row['rate_codec'],row['rate_payload']), (510000,8_000_000,5))
        self.assertEqual((row['rate_feedback_us'],row['rate_applied_us'],row['rate_first_us']),(1,2,4))
        self.assertEqual(row['rate_encoded_us'],5)
        self.assertEqual(row['rate_floor_frame'],0)
        base.codec.bit_rate=510000
        stream.target_bitrate=765000
        stream.encode(frame)
        self.assertEqual(stream.snapshot()['rate_low'],1)
        self.assertEqual(stream.snapshot()['rate_accepted'],510000)
        self.assertEqual(stream.snapshot()['rate_updates'],2)
        self.assertEqual(row['rate_encoded'],1)
        self.assertEqual(stream.snapshot()['rate_payload'],5)
        self.assertTrue(all(type(v) is int for v in stream.snapshot().values()))
        self.assertFalse(any(v is frame or v is returned for v in vars(stream).values()))

    def test_concurrent_update_is_observable_and_never_replayed(self):
        def callback():
            probe.target_bitrate=800_000
            return [b'a'], 42
        probe = EncoderRates(Obj(target_bitrate=2_000_000,encode=callback),
                             iter([0,1000,2000,3000,4000,5000]).__next__)
        probe.encode()
        r = probe.snapshot()
        self.assertEqual((r['rate_first_us'],r['rate_feedback_us'],r['rate_encoded_us']), (1,2,5))
        self.assertEqual((r['rate_input'],r['rate_output']), (2_000_000,800_000))
        self.assertNotIn('rate_codec',r)

    def test_no_new_error_or_lazy_result_consumption(self):
        it = iter([b'fragment'])
        base = Obj(target_bitrate=10, encode=Mock(return_value=(it, 0)))
        probe = EncoderRates(base)
        self.assertIs(probe.encode()[0],it)
        self.assertEqual(next(it),b'fragment')
        self.assertNotIn('rate_payload',probe.snapshot())
        base.encode.side_effect = ValueError('rejected')
        with self.assertRaisesRegex(ValueError,'rejected'):
            probe.encode()
        self.assertEqual(probe.snapshot()['rate_errors'],2)

    async def test_bound_only_for_own_pacer_and_discarded_if_unused(self):
        async def send(*a): pass
        s = Obj(_RTCRtpSender__started=False, _RTCRtpSender__encoder=None,
                transport=Obj(_send_rtp=send), _ssrc=42, _next_encoded_frame=send)
        p = VideoPreparation(Counter())
        p.pending=asyncio.create_task(asyncio.sleep(0))
        p.encoder=Obj(target_bitrate=8_000_000, codec=Obj(bit_rate=8_000_000))
        await p.bind(Obj(sender=s,_codecs=[Obj(mimeType='video/H264')]), wrap=EncoderRates)
        self.assertIsInstance(s._RTCRtpSender__encoder,EncoderRates)
        pc = Obj()
        VideoPacer.install(pc,s,smooth=True,fine=True,slice_tcp=True,rate_meter=True)
        pacer = pc.video_pacer
        self.assertEqual(pacer.snapshot()['rate_open'],8_000_000)
        for i, marker in ((1,0), (1,128), (2,128)):
            packet = bytes([128,96|marker,0,0])+i.to_bytes(4,'big')+(42).to_bytes(4,'big')+b'x'
            await s.transport._send_rtp(packet)
        self.assertEqual(pacer.snapshot()['rate_first_rtp'],26)
        self.assertEqual(pacer.snapshot()['rate_first_rtp'],26)
        p.release_unused(s)
        self.assertIsNone(s._RTCRtpSender__encoder)
        self.assertEqual(pacer.snapshot()['rate_bound'],0)
        pacer.detach(pc)
        self.assertNotIn('rate_bound',pacer.snapshot())
        VideoPacer.install(pc,s,smooth=True,fine=True,slice_tcp=True)
        self.assertNotIn('rate_bound',pc.video_pacer.snapshot())
        pc.video_pacer.detach(pc)

    async def test_real_aiortc_remb_and_output_parity(self):
        from av import VideoFrame
        from aiortc import RTCRtpSender
        from aiortc.codecs.h264 import H264Encoder, MIN_BITRATE
        from aiortc.rtp import RTCP_PSFB_APP, RtcpPsfbPacket, pack_remb_fci
        observed = EncoderRates(H264Encoder())
        control = H264Encoder()
        for encoder in (control,observed):
            holder = Obj(_ssrc=7, _RTCRtpSender__encoder=encoder, _RTCRtpSender__log_debug=Mock())
            before = encoder.target_bitrate
            for which,expected in ((2,before),(7,MIN_BITRATE)):
                packet = RtcpPsfbPacket(fmt=RTCP_PSFB_APP,ssrc=9,media_ssrc=0,
                                       fci=pack_remb_fci(96000,[which]))
                await RTCRtpSender._handle_rtcp_packet(holder,packet)
                self.assertEqual(encoder.target_bitrate,expected)
        for n in range(4):
            def encode(enc):
                image = VideoFrame(128,192,'yuv420p')
                for i,plane in enumerate(image.planes):
                    plane.update(bytes([n*25+30 if not i else 128])*plane.buffer_size)
                image.pts=n
                image.time_base=Fraction(1,50)
                return enc.encode(image,force_keyframe=(n==2))
            self.assertEqual(encode(observed),encode(control))
        row = observed.snapshot()
        self.assertEqual(row['rate_updates'],1)
        self.assertEqual((row['rate_requested'],row['rate_input'],row['rate_codec']),
                         (96000,MIN_BITRATE,MIN_BITRATE))
        self.assertEqual(row['rate_encoded'],4)
        self.assertGreater(row['rate_bytes'],row['rate_payload'])
        self.assertEqual(row['rate_errors'],0)
