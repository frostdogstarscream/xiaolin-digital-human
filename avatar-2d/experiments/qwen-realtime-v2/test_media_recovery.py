"""Replay stalled video windows with no real network, microphone or GPU."""
import asyncio
import os
import runpy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock, patch

from performance_monitor import PerformanceMonitor, VideoPacer


class PacingTests(unittest.IsolatedAsyncioTestCase):
    async def test_repair_meter_partitions_repeats_without_changing_control(self):
        for enabled in (False, True):
            retry, pc = AsyncMock(), Obj()
            history = {i: Obj(sequence_number=i, payload=b'x' * 981) for i in range(35)}
            sender = Obj(transport=Obj(_send_rtp=AsyncMock()), _ssrc=44,
                         _next_encoded_frame=AsyncMock(), _retransmit=retry,
                         _RTCRtpSender__rtp_history=history)
            VideoPacer.install(pc, sender, coalesce=True, fine=True, smooth=True, slice_tcp=True,
                               yield_repeats=enabled, repair_meter=True)
            p = pc.video_pacer
            now = 0.
            p.clock = lambda: now
            p.observe_path(dict(route_id=3, rtt_ms=470))
            for i in range(34):
                await sender._retransmit(i)
            now = .030
            await sender._retransmit(0)  # existing 80 ms guard
            now = .125
            await sender._retransmit(0)
            history[1] = Obj(sequence_number=1, payload=b'n')
            await sender._retransmit(1)
            await sender._retransmit(34)
            await sender._retransmit(101)  # not in history
            self.assertEqual(retry.await_count, 38-int(enabled))
            row = p.snapshot()
            self.assertEqual((row['nack_requests'], row['repair_first'], row['repair_repeats'],
                              row['history_misses']), (39, 36, 2, 1))
            self.assertEqual((row['repair_guard'], row['repair_candidates'], row['repair_payload']),
                             (int(enabled), 1, 981))
            self.assertEqual(row.get('nack_rtt_skips', 0), int(enabled))
            now = .235
            await sender._retransmit(0)
            # A snapshot rolls the short counters but keeps packet identity.
            self.assertEqual(p.repeat_candidates, 1)
            now = .5
            await sender._retransmit(0)
            row = p.snapshot()
            self.assertEqual((row['repair_first'], row['repair_repeats'], row['repair_candidates']),
                             (0, 2, 1))
            p.detach(pc)
            self.assertIs(sender._retransmit, retry)

    async def test_relay_feedback_storm_never_blocks_new_packets_and_decays(self):
        retry, pc = AsyncMock(), Obj()
        history = {i: Obj(sequence_number=i) for i in range(33)}
        sender = Obj(transport=Obj(_send_rtp=AsyncMock()), _ssrc=44,
                     _next_encoded_frame=AsyncMock(), _retransmit=retry,
                     _RTCRtpSender__rtp_history=history)
        VideoPacer.install(pc, sender, coalesce=True)
        now = [0.]
        pc.video_pacer.clock = lambda: now[0]
        for i in range(32):
            await sender._retransmit(i)
        now[0]=.055
        await sender._retransmit(1)
        await sender._retransmit(32)
        self.assertEqual(retry.await_count,33)
        self.assertEqual(pc.video_pacer.snapshot()['nack_pressure_skips'],1)
        now[0]=.081
        await sender._retransmit(1)
        now[0]=.5
        await sender._retransmit(1)
        now[0]=.53
        await sender._retransmit(1)
        self.assertEqual(retry.await_count,36)
        pc.video_pacer.detach(pc)

    async def test_tcp_repeat_guard_requires_recent_high_rtt_and_local_pressure(self):
        for route,rtt,enabled,expected in [(1,900,True,0),(2,900,True,0),
                                           (3,90,True,0),(3,900,False,0),(3,900,True,1)]:
            retry, pc = AsyncMock(), Obj()
            history = {i: Obj(sequence_number=i) for i in range(40)}
            sender = Obj(transport=Obj(_send_rtp=AsyncMock()), _ssrc=44,
                         _next_encoded_frame=AsyncMock(), _retransmit=retry,
                         _RTCRtpSender__rtp_history=history)
            VideoPacer.install(pc, sender, coalesce=True, yield_repeats=enabled)
            now = [0.]
            pacer = pc.video_pacer
            pacer.clock = lambda: now[0]
            pacer.observe_path(dict(route_id=route,rtt_ms=rtt))
            await sender._retransmit(0)
            now[0] = .11
            await sender._retransmit(0)  # no burst
            for seq in range(1,34):
                await sender._retransmit(seq)
            now[0] = .25
            await sender._retransmit(1)
            self.assertEqual(retry.await_count, 36-expected)
            row = pacer.snapshot()
            self.assertEqual(row.get('nack_rtt_skips',0), expected)
            self.assertEqual(row.get('nack_rtt_guard_ms',0), 800*expected)
            history[1] = Obj(sequence_number=1)
            await sender._retransmit(1)  # same sequence after replacement
            self.assertEqual(retry.await_count,37-expected)
            for t in (2.,3.):
                now[0] = t
                if t==3.:
                    pacer.observe_path(dict(route_id=3,rtt_ms=500))
                    pacer.observe_path(dict(route_id=1,rtt_ms=500))
                for seq in range(32):
                    await sender._retransmit(seq)
                now[0] += .11
                await sender._retransmit(1)
                self.assertEqual(pacer.snapshot().get('nack_rtt_skips',0),0)
            pc.video_pacer.detach(pc)

    async def test_only_same_packet_repeats_inside_one_frame_are_coalesced(self):
        for enabled in (False, True):
            retry, pc = AsyncMock(), Obj()
            history = {7: Obj(sequence_number=7)}
            sender = Obj(transport=Obj(_send_rtp=AsyncMock()), _ssrc=44,
                         _next_encoded_frame=AsyncMock(), _retransmit=retry,
                         _RTCRtpSender__rtp_history=history)
            VideoPacer.install(pc, sender, coalesce=enabled)
            now = [0.]
            pc.video_pacer.clock = lambda: now[0]
            await sender._retransmit(7)
            now[0] = .019
            await sender._retransmit(7)
            self.assertEqual(retry.await_count, 1 if enabled else 2)
            self.assertEqual(pc.video_pacer.snapshot()['nack_coalesced'], int(enabled))
            now[0] = .021
            await sender._retransmit(7)
            history[7] = Obj(sequence_number=7)
            await sender._retransmit(7)
            await sender._retransmit(8)
            self.assertEqual(retry.await_count, 4 if enabled else 5)
            self.assertEqual(pc.video_pacer.snapshot()['history_misses'], 1)
            pc.video_pacer.detach(pc)
            self.assertIs(sender._retransmit, retry)

    async def test_bound_per_frame_bypass_audio_rtx_control_and_keep_payloads(self):
        now, sent = [0.], []
        async def sleep(seconds):
            now[0] += seconds
        async def send(packet):
            sent.append(packet)
        def pkt(ssrc=123, stamp=5, pt=96):
            return bytes([128,pt,0,0])+stamp.to_bytes(4,'big')+ssrc.to_bytes(4,'big')+bytes(1288)
        pace=VideoPacer(send,123,lambda:now[0],sleep)
        pace.packet_count=106
        packets=[pkt()]*6+[pkt(100),pkt(124),pkt(pt=200),b'x']
        for data in packets:
            await pace(data)
        self.assertEqual(now[0],0)
        self.assertEqual(sent,packets)
        for _ in range(100):
            await pace(pkt())
        self.assertAlmostEqual(now[0],.015)
        await pace(pkt(stamp=6))
        self.assertAlmostEqual(now[0],.015)
        row=pace.snapshot()
        self.assertEqual(row['max_frame_bytes'],106*1300)
        self.assertLessEqual(row['max_burst_bytes'],12*1300)
        self.assertEqual((row['pacing_waits'],row['max_pacing_ms']),(8,15))
        self.assertEqual(pace.snapshot()['pacing_waits'],0)

    async def test_late_wakeup_is_measured_separately_and_never_compounds(self):
        now=[0.]
        async def late(delay):
            now[0]+=delay+.035
        pacer=VideoPacer(AsyncMock(),123,lambda:now[0],late)
        pacer.packet_count=50
        for _ in range(50):
            await pacer(bytes([128,96])+bytes(6)+(123).to_bytes(4,'big'))
        row=pacer.snapshot()
        self.assertEqual(row['pacing_waits'],1)
        self.assertEqual(row['max_pacing_oversleep_ms'],35)
        self.assertGreater(row['max_pacing_ms'],35)
        self.assertEqual(pacer.snapshot()['max_pacing_oversleep_ms'],0)

    async def test_only_selected_transport_is_wrapped(self):
        pc=Obj()
        one,two=Obj(_send_rtp=Mock()),Obj(_send_rtp=Mock())
        VideoPacer.install(pc,Obj(transport=one,_ssrc=44,_next_encoded_frame=AsyncMock()))
        self.assertIs(one._send_rtp,pc.video_pacer)
        self.assertIsInstance(two._send_rtp,Mock)

    async def test_detach_restores_inherited_and_explicit_methods(self):
        class Sender:
            _ssrc = 10
            async def _next_encoded_frame(self, codec):
                return codec
        pc, sender = Obj(), Sender()
        original, retry = AsyncMock(), AsyncMock()
        sender.transport = Obj(_send_rtp=original)
        sender._RTCRtpSender__rtp_history = {}
        sender._retransmit = retry
        VideoPacer.install(pc, sender)
        pacer = pc.video_pacer
        pacer.detach(pc)
        pacer.detach(pc)
        self.assertNotIn("_next_encoded_frame", vars(sender))
        self.assertEqual(await sender._next_encoded_frame("test"), "test")
        self.assertIs(sender._retransmit, retry)
        self.assertIs(sender.transport._send_rtp, original)
        self.assertFalse(hasattr(pc, "video_pacer"))
        self.assertFalse(pacer._hooks)

    async def test_detach_never_overrides_replacement(self):
        pc = Obj()
        sender = Obj(transport=Obj(_send_rtp=AsyncMock()), _ssrc=44, _next_encoded_frame=AsyncMock())
        VideoPacer.install(pc, sender)
        old = pc.video_pacer
        pc.video_pacer = replacement = Mock()
        sender.transport._send_rtp = forward = AsyncMock()
        old.detach(pc)
        self.assertIs(pc.video_pacer, replacement)
        self.assertIs(sender.transport._send_rtp, forward)

    async def test_observe_actual_history_hits_wraparound_and_preserve_retransmit(self):
        pc=Obj()
        frame=Obj(payloads=[b'a']*100)
        original=AsyncMock(return_value=frame)
        retry=AsyncMock()
        sender=Obj(transport=Obj(_send_rtp=AsyncMock()),_ssrc=44,_next_encoded_frame=original,
                   _retransmit=retry,_RTCRtpSender__rtp_history={0:Obj(sequence_number=0)})
        VideoPacer.install(pc,sender,enabled=False)
        self.assertIs(await sender._next_encoded_frame('h264'),frame)
        self.assertEqual(pc.video_pacer.packet_count,100)
        pc.video_pacer.last_seq=100
        await sender._retransmit(0)
        await sender._retransmit(65500)
        row=pc.video_pacer.snapshot()
        self.assertEqual(retry.await_count,2)
        self.assertEqual((row['nack_requests'],row['history_misses'],row['nack_age_128_511']),(2,1,1))


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.monitor = PerformanceMonitor(Path('.'))
        self.video = Obj(track=Obj(kind='video'), _send_keyframe=Mock())
        self.audio = Obj(track=Obj(kind='audio'), _send_keyframe=Mock())
        self.pc = Obj(connectionState='connected',getSenders=lambda:[self.audio,self.video])

    def window(self, t, **overrides):
        row = dict(window_ms=1000, framesReceived=50, framesDecoded=0, video_received=500,
                   freezeCount=0, can_refresh=1)
        row.update(overrides)
        with patch('performance_monitor.time.monotonic',return_value=t), patch('performance_monitor.enqueue'):
            self.monitor.observe(row,pc=self.pc)
        return self.monitor.windows[-1]

    def test_timeout_trial_is_independent_and_requires_the_standby_fix(self):
        from rtc_transport import TransportPolicy
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as home:
            root=Path(home)
            env=dict(AVATAR_RTC_TRIAL='b3',AVATAR_RTC_SLICE='1',
                     AVATAR_RTC_RELAY_RECOVERY='1',AVATAR_RTC_STATS_TIMEOUT='1')
            def resolve(**change):
                p=TransportPolicy.resolve(bundle_host='',studio=True,root=root,env={**env,**change})
                self.assertEqual(p.stats_timeout,p.summary().get('stats_timeout',False))
                return p.stats_timeout
            self.assertFalse(resolve())
            (root/'.validating').touch()
            self.assertTrue(resolve())
            self.assertFalse(resolve(AVATAR_RTC_STATS_TIMEOUT=''))
            for key,value in [('SLICE',''),('RELAY_RECOVERY',''),('STATS_TIMEOUT','2'),
                              ('MEDIA_CLOCK','1'),('MAIN','6800'),('RATE_METER','1')]:
                with self.subTest(key=key),self.assertRaises(ValueError):
                    resolve(**{'AVATAR_RTC_'+key:value})
            (root/'activated.json').touch()
            self.assertFalse(resolve())

    def test_bounded_stats_counters(self):
        row=self.window(1,stats_timeouts=1,stats_skips=0)
        self.assertEqual((row['stats_timeouts'],row['stats_skips']),(1,0))
        row=self.window(2,stats_timeouts=True,stats_skips=1000001)
        self.assertNotIn('stats_timeouts',row)
        self.assertNotIn('stats_skips',row)

    def test_extra_requests_limited_even_while_pli_storm_continues(self):
        for i in range(10):
            sample = self.window(i,pliCount=5)
            self.assertEqual(sample['state'],'decoder_stalled')
            self.assertEqual(bool(sample.get('refresh_requested')), i in (1,4,7))
        self.assertEqual(self.video._send_keyframe.call_count,3)
        self.audio._send_keyframe.assert_not_called()

    def test_needs_two_consecutive_playing_connected_windows_with_packets(self):
        self.window(0)
        self.window(1,framesDecoded=50,presented_fps=0)
        self.window(2)
        self.window(3,can_refresh=0)
        self.window(4)
        self.window(7)
        self.window(8,video_received=0)
        self.pc.connectionState='disconnected'
        self.window(9)
        self.pc.connectionState='connected'
        self.window(10,framesReceived=0)
        self.video._send_keyframe.assert_not_called()
        self.assertEqual(self.window(11,framesReceived=0)['refresh_requested'],1)

    def test_unsupported_hook_or_already_closed_sender_does_not_affect_session(self):
        self.window(0)
        self.video._send_keyframe.side_effect=RuntimeError('closed')
        self.assertEqual(self.window(1)['refresh_requested'],0)
        del self.video._send_keyframe
        self.window(4)
        self.assertEqual(self.window(5)['refresh_requested'],0)
        self.audio._send_keyframe.assert_not_called()

    def test_encoder_output_profile_keeps_original_rate_size_and_timing(self):
        class Base:
            codec=None
            target_bitrate=8000000
            def _split_bitstream(self, raw):
                yield raw
        frame=Obj(width=1080,height=1920)
        ctx=Obj(open=Mock(),encode=Mock(return_value=[b'frame']))
        av=Obj(CodecContext=Obj(create=lambda *_:ctx),
               video=Obj(frame=Obj(PictureType=Obj(I=1,NONE=0))))
        codecs=Obj(h264=Obj(H264Encoder=Base),CODECS={'video':[]})
        filename=Path(__file__).resolve().parents[1]/'presenter-50fps'/'encoder50.py'
        with patch.dict(sys.modules,{'av':av,'aiortc':Obj(codecs=codecs),'aiortc.codecs':codecs}), \
             patch.dict(os.environ,{'XIAOLIN_VIDEO_ENCODER':'h264_nvenc'}):
            runpy.run_path(str(filename))['configure']()
            prepared=codecs.H264Encoder()
            prepared.open_display()
            ctx.open.assert_called_once_with()
            ctx.encode.assert_not_called()
            self.assertIs(prepared.codec,ctx)
            self.assertEqual(list(prepared._encode_frame(frame,False)),[b'frame'])
            ctx.encode.assert_called_once_with(frame)
            with self.assertRaises(RuntimeError):
                prepared.open_display()
            encoder=codecs.H264Encoder()
            for force in [False,True,False]:
                self.assertEqual(list(encoder._encode_frame(frame,force)),[b'frame'])
                self.assertEqual(frame.pict_type,int(force))
            self.assertEqual(ctx.options['forced-idr'],'1')
            self.assertEqual((ctx.gop_size,ctx.width,ctx.height,ctx.framerate,ctx.bit_rate),
                             (100,1080,1920,50,8000000))
            self.assertEqual((ctx.time_base.numerator,ctx.time_base.denominator),(1,90000))


class PublicBundleTests(unittest.TestCase):
    mdns = "a=candidate:1 1 udp 810 host-a.local 40000 typ host\r\n"
    primary = "a=candidate:2 1 udp 800 1.1.1.1 20000 typ srflx\r\n"
    relay = "a=candidate:3 1 udp 709 8.8.8.8 10005 typ relay\r\n"
    head = "v=0\r\na=group:BUNDLE 0 1\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=mid:0\r\n"
    video = "m=video 0 UDP/TLS/RTP/SAVPF 96\r\na=mid:1\r\n"
    offer = head + mdns + primary + relay + video

    def test_only_public_dedicated_mapped_cloud_advertises_one_transport(self):
        from video_policy import cloud_bundle_host
        with patch.dict(os.environ, XIAOLIN_BIND_IP="10.0.0.1", XIAOLIN_TURN_HOST="8.8.8.8",
                        PEIZONG_LOCAL_TURN="1", PEIZONG_BUNDLE_ICE="1"):
            self.assertIsNone(cloud_bundle_host(peizong=False))
            self.assertEqual(cloud_bundle_host(peizong=True), "8.8.8.8")
            for change in ({"XIAOLIN_BIND_IP":"8.8.8.8"}, {"XIAOLIN_TURN_HOST":""},
                           {"PEIZONG_LOCAL_TURN":"0"}, {"PEIZONG_BUNDLE_ICE":"0"}):
                with patch.dict(os.environ, change):
                    self.assertIsNone(cloud_bundle_host(peizong=True))

    def test_b3_mapped_direct_requires_public_srflx_and_one_bundle(self):
        from video_policy import public_bundle_offer
        sdp=self.offer.replace(self.relay, "")
        self.assertEqual(public_bundle_offer(sdp, "8.8.8.8", direct_trial=True),
                         sdp.replace(self.mdns, ""))
        for unsafe in [sdp.replace(self.primary,""), sdp.replace("1.1.1.1","10.0.0.1"),
                       sdp.replace("BUNDLE 0 1","BUNDLE 1 0"),sdp+self.relay]:
            self.assertEqual(public_bundle_offer(unsafe, "8.8.8.8", direct_trial=True),unsafe)
        self.assertEqual(public_bundle_offer(sdp, None, direct_trial=True),sdp)

    def test_keep_payloads_and_candidate_order_and_only_remove_local_names(self):
        from video_policy import public_bundle_offer
        literal = self.mdns.replace("host-a.local", "10.0.0.1")
        remote = self.mdns.replace("host-a.local", "some.local.invalid")
        sdp = self.head + literal + self.mdns + remote + self.primary + self.relay + self.video
        self.assertEqual(public_bundle_offer(sdp, "8.8.8.8"), sdp.replace(self.mdns, ""))
        self.assertEqual(public_bundle_offer(sdp, None), sdp)

    def test_leave_single_paths_and_multi_transport_or_non_public_offers_untouched(self):
        from video_policy import public_bundle_offer
        for offered in (self.offer.replace(self.primary, ""), self.offer.replace(self.relay, ""),
                        self.head+self.mdns+self.primary+self.video+self.relay, self.head+self.mdns+self.video,
                        self.offer.replace("1.1.1.1","192.168.1.1"), self.offer.replace("8.8.8.8","8.8.4.4"),
                        self.offer.replace("20000","0"), self.offer.replace("10005","oops"),
                        self.offer.replace("1 udp 709","2 udp 709"), self.offer.replace("1 udp 800","1 tcp 800"),
                        self.offer.replace("BUNDLE 0 1","BUNDLE 1 0"), self.offer.replace("mid:1","mid:2")):
            with self.subTest(offer=offered):
                self.assertEqual(public_bundle_offer(offered, "8.8.8.8"), offered)


class VideoPreparationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from collections import Counter
        from video_policy import VideoPreparation
        self.prep = VideoPreparation(Counter())
        self.encoder = Mock()
        self.prep._open = Mock(return_value=self.encoder)
        self.video = Obj(sender=Obj(_RTCRtpSender__encoder=None, _RTCRtpSender__started=False),
                         _codecs=[Obj(mimeType="video/H264")])

    async def test_setup_once_consumed_once_and_unconnected_peer_released(self):
        p = self.prep
        p.start(asyncio.create_task)
        p.start(asyncio.create_task)
        await p.bind(self.video)
        self.assertIsNone(p.pending)
        self.assertIsNone(p.encoder)
        self.assertIs(getattr(self.video.sender, p.SLOT), self.encoder)
        p.start(asyncio.create_task)
        await p.bind(self.video)
        p._open.assert_called_once_with()
        self.assertEqual(p.counts['encoder_bound'], 1)
        p.release_unused(self.video.sender)
        self.assertIsNone(getattr(self.video.sender, p.SLOT))

    async def test_keep_bound_sender_after_it_has_started(self):
        p = self.prep
        p.start(asyncio.create_task)
        await p.bind(self.video)
        self.video.sender._RTCRtpSender__started = True
        p.release_unused(self.video.sender)
        self.assertIs(getattr(self.video.sender, p.SLOT), self.encoder)

    async def test_no_override_of_another_encoder_or_codec(self):
        from video_policy import VideoPreparation
        for mime, slot, started in (('video/VP8',None,False),('video/H264',object(),False),
                                     ('video/H264',None,True)):
            with self.subTest(mime=mime,started=started):
                p = VideoPreparation(self.prep.counts)
                p._open = self.prep._open
                self.video._codecs[0].mimeType = mime
                setattr(self.video.sender,p.SLOT,slot)
                self.video.sender._RTCRtpSender__started = started
                p.start(asyncio.create_task)
                await p.pending
                await p.bind(self.video)
                self.assertIsNone(p.encoder)
                self.assertIs(getattr(self.video.sender,p.SLOT),slot)
        self.assertFalse(self.prep.counts['encoder_bound'])

    async def test_missing_private_slot_falls_back(self):
        p = self.prep
        del self.video.sender._RTCRtpSender__encoder
        p.start(asyncio.create_task)
        await p.bind(self.video)
        self.assertFalse(hasattr(self.video.sender,p.SLOT))

    async def test_failed_initialization_falls_back(self):
        p = self.prep
        p._open.side_effect = RuntimeError('unavailable')
        p.start(asyncio.create_task)
        await p.bind(self.video)
        self.assertIsNone(getattr(self.video.sender,p.SLOT))
        self.assertEqual(p.counts['encoder_open_fallback'],1)

    async def test_discard_pending_preparation(self):
        p = self.prep
        p.start(asyncio.create_task)
        task = p.pending
        p.discard()
        await asyncio.gather(task,return_exceptions=True)
        await p.bind(self.video)
        self.assertIsNone(getattr(self.video.sender,p.SLOT))
        self.assertIsNone(p.encoder)

    async def test_discard_completed_preparation(self):
        p = self.prep
        p.start(asyncio.create_task)
        await p.pending
        self.assertIs(p.encoder,self.encoder)
        p.discard()
        self.assertIsNone(p.encoder)


class RetransmissionHistory(unittest.IsolatedAsyncioTestCase):
    def test_role_scoped_default_and_rollback(self):
        from video_policy import configure_history
        with patch.dict(os.environ, clear=True):
            sender=Obj(RTP_HISTORY_SIZE=128)
            self.assertEqual(configure_history(sender, peizong=False),128)
            self.assertEqual(configure_history(sender, peizong=True),512)
            os.environ["PEIZONG_RTP_HISTORY"]="128"
            os.environ["XIAOLIN_RTP_HISTORY"]="512"
            self.assertEqual(configure_history(sender, peizong=True),128)
            self.assertEqual(configure_history(sender, peizong=False),512)
            self.assertEqual(configure_history(Obj(RTP_HISTORY_SIZE=2048), peizong=True),2048)
            self.assertIsNone(configure_history(Obj(), peizong=True))

    async def test_late_feedback_across_sequence_wrap_uses_real_aiortc_retransmit(self):
        from aiortc import rtcrtpsender as rtc
        from rtc_transport import TransportPolicy
        for limit,distance,expected in [(128,200,0),(512,200,1),(512,700,0),(1024,700,1),(1024,1025,0)]:
            with self.subTest(limit=limit,distance=distance),patch.object(rtc,'RTP_HISTORY_SIZE',128),patch.dict(
                os.environ,PEIZONG_RTP_HISTORY=str(min(limit,512))):
                policy=TransportPolicy(trial='history' if limit==1024 else '')
                size=policy.history(rtc,dedicated=True)
                self.assertEqual(size,limit)
                sent=AsyncMock()
                sender=Obj(transport=Obj(_send_rtp=sent),
                           _RTCRtpSender__rtx_payload_type=None,
                           _RTCRtpSender__log_debug=Mock(),
                           _RTCRtpSender__rtp_header_extensions_map=None)
                target=65500
                history={}
                for i in range(distance):
                    seq=(target+i)%65536
                    history[seq%size]=Obj(sequence_number=seq,serialize=lambda _:b'video')
                sender._RTCRtpSender__rtp_history=history
                await rtc.RTCRtpSender._retransmit(sender,target)
                self.assertEqual(sent.await_count,expected)
                if expected:
                    sent.assert_awaited_once_with(b'video')


if __name__=='__main__':
    unittest.main()
