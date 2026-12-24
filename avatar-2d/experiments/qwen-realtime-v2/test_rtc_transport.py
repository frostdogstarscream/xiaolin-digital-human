"""Transport experiments must remain isolated and leave the D defaults intact."""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from rtc_transport import TransportPolicy, VideoPacer
from peizong_search import instructions


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_budget_is_peer_local_and_restored_on_failure(self):
        from rtc_transport import direct_gather_budget
        class Connection:
            async def get_component_candidates(self,component,addresses,timeout=5):
                return timeout
        conn=Connection()
        ice=SimpleNamespace(_connection=conn,state='new')
        sender=SimpleNamespace(transport=SimpleNamespace(transport=SimpleNamespace(iceGatherer=ice)))
        with self.assertRaises(RuntimeError):
            with direct_gather_budget(sender,True):
                self.assertEqual(await conn.get_component_candidates(1,[]),.35)
                self.assertEqual(await conn.get_component_candidates(1,[],.1),.1)
                self.assertEqual(await Connection().get_component_candidates(1,[]),5)
                raise RuntimeError()
        self.assertNotIn('get_component_candidates',vars(conn))
        with direct_gather_budget(sender,False):
            self.assertEqual(await conn.get_component_candidates(1,[]),5)
        ice.state='completed'
        with direct_gather_budget(sender,True):
            self.assertEqual(await conn.get_component_candidates(1,[]),5)

    def test_trial_requires_inactive_studio_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            env={'AVATAR_RTC_TRIAL':'combo'}
            def policy(studio=True):
                return TransportPolicy.resolve(bundle_host=None,studio=studio,root=root,env=env)
            self.assertEqual(policy().trial,'')
            self.assertEqual(policy().playout_ms,60)
            (root/'.validating').touch()
            self.assertEqual(policy(False).trial,'')
            self.assertIsNone(policy(False).playout_ms)
            self.assertTrue(policy().smooth)
            self.assertTrue(policy().pacing)
            env['AVATAR_RTC_TRIAL']='stable'
            self.assertEqual(policy().trial,'stable')
            self.assertEqual(policy().playout_ms,60)
            self.assertTrue(policy().smooth)
            self.assertEqual(policy(False).trial,'')
            env['AVATAR_RTC_TRIAL']='buffer'
            self.assertEqual(policy().playout_ms,90)
            env['AVATAR_RTC_TRIAL']='typo'
            with self.assertRaises(ValueError):
                policy()
            (root/'activated.json').touch()
            self.assertEqual(policy().trial,'')

    def test_trace_requires_explicit_switch_on_inactive_b3(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {'AVATAR_RTC_TRIAL': 'b3', 'AVATAR_RTC_TX_TRACE': '1'}
            def policy(studio=True):
                return TransportPolicy.resolve(bundle_host=None, studio=studio, root=root, env=env)
            self.assertFalse(policy().trace_sends)
            (root/'.validating').touch()
            self.assertTrue(policy().summary()['trace_sends'])
            self.assertFalse(policy(False).trace_sends)
            env['AVATAR_RTC_TRIAL'] = 'stable'
            self.assertFalse(policy().trace_sends)
            env['AVATAR_RTC_TRIAL'] = 'b3'
            env.pop('AVATAR_RTC_TX_TRACE')
            self.assertNotIn('trace_sends', policy().summary())
            env['AVATAR_RTC_TX_TRACE'] = '1'
            (root/'activated.json').touch()
            self.assertFalse(policy().trace_sends)

    def test_yield_requires_isolated_b3_and_explicit_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {'AVATAR_RTC_TRIAL': 'b3', 'AVATAR_RTC_YIELD': '1'}
            def policy(studio=True):
                return TransportPolicy.resolve(bundle_host=None, studio=studio, root=root, env=env)
            self.assertFalse(policy().yield_repeats)
            (root/'.validating').touch()
            self.assertTrue(policy().summary()['yield_repeats'])
            self.assertFalse(policy().trace_sends)
            self.assertFalse(policy(False).yield_repeats)
            env['AVATAR_RTC_TRIAL'] = 'stable'
            self.assertFalse(policy().yield_repeats)
            env['AVATAR_RTC_TRIAL'] = 'b3'
            (root/'activated.json').touch()
            self.assertFalse(policy().yield_repeats)

    @staticmethod
    def install_trace(send, enabled=True):
        async def encode(codec):
            return None
        transport = SimpleNamespace(_send_rtp=send)
        video = SimpleNamespace(transport=transport, _ssrc=11, _rtx_ssrc=33,
                                _next_encoded_frame=encode, track=SimpleNamespace(kind='video'))
        audio = SimpleNamespace(transport=transport, _ssrc=22, track=SimpleNamespace(kind='audio'))
        pc = SimpleNamespace(getSenders=lambda: [video, audio])
        VideoPacer.install(pc, video, enabled=False, trace_sends=enabled)
        return pc, transport

    @staticmethod
    def rtp(ssrc, seq, pt=96):
        return bytes([128,pt])+seq.to_bytes(2,'big')+bytes(4)+ssrc.to_bytes(4,'big')

    async def test_send_counters_keep_streams_peers_and_windows_separate(self):
        sent = []
        async def send(data):
            sent.append(data)
            return len(data)
        pc, transport = self.install_trace(send)
        other, _ = self.install_trace(send)
        default, _ = self.install_trace(send, False)
        self.assertFalse(any(k.startswith('tx_') for k in default.video_pacer.snapshot()))
        frames = [self.rtp(11,65535),self.rtp(22,7),self.rtp(33,45),
                  self.rtp(22,8,200),self.rtp(99,0),b'']
        for packet in frames:
            self.assertEqual(await transport._send_rtp(packet),len(packet))
        self.assertEqual(sent,frames)
        row=pc.video_pacer.snapshot()
        for stream in ['audio','video','rtx']:
            self.assertEqual(row['tx_'+stream+'_completed'],1)
        self.assertEqual(other.video_pacer.snapshot()['tx_video_attempts'],0)
        for ssrc,seq in [(11,0),(11,2),(11,1),(11,3),(22,8),(33,47)]:
            await transport._send_rtp(self.rtp(ssrc,seq))
        row=pc.video_pacer.snapshot()
        self.assertEqual(row['tx_video_attempts'],4)
        self.assertEqual(row['tx_video_gaps'],1)
        self.assertEqual(row['tx_video_late'],1)
        self.assertEqual(row['tx_rtx_gaps'],1)
        self.assertEqual(row['tx_audio_gaps'],0)
        pc.video_pacer.detach(pc)
        self.assertIs(transport._send_rtp,send)

    async def test_send_exceptions_and_cross_window_pending(self):
        import asyncio
        clock=[0.]
        async def send(data):
            if data[3] == 1:
                clock[0] += .025
                raise OSError('test')
            if data[3] == 2:
                raise asyncio.CancelledError()
            row=pc.video_pacer.snapshot()
            self.assertEqual(row['tx_audio_pending'],1)
            self.assertEqual(row['tx_audio_attempts'],1)
        pc,transport=self.install_trace(send)
        pc.video_pacer.clock=lambda: clock[0]
        with self.assertRaises(OSError):
            await transport._send_rtp(self.rtp(22,1))
        with self.assertRaises(asyncio.CancelledError):
            await transport._send_rtp(self.rtp(22,2))
        row=pc.video_pacer.snapshot()
        self.assertEqual(row['tx_audio_errors'],1)
        self.assertEqual(row['tx_audio_cancelled'],1)
        self.assertEqual(row['tx_audio_peak_ms'],25)
        await transport._send_rtp(self.rtp(22,3))
        row=pc.video_pacer.snapshot()
        self.assertEqual((row['tx_audio_attempts'],row['tx_audio_completed'],row['tx_audio_pending']),(0,1,0))

    def test_history_changes_only_on_isolated_startup(self):
        with patch.dict(os.environ,{},clear=True):
            for trial,size in [('',512),('quick',512),('smooth',512),('history',1024),('combo',1024),('stable',1024),('b3',1024)]:
                sender=SimpleNamespace(RTP_HISTORY_SIZE=128)
                policy=TransportPolicy(trial=trial)
                self.assertEqual(policy.history(sender,dedicated=True),size)
                self.assertEqual(sender.RTP_HISTORY_SIZE,size)
            os.environ['PEIZONG_RTP_HISTORY']='128'
            self.assertEqual(policy.history(sender:=SimpleNamespace(RTP_HISTORY_SIZE=128),dedicated=True),128)
            self.assertEqual(policy.history(sender,dedicated=False),128)

    async def test_smoothing_spreads_one_frame_and_skips_backlog(self):
        now=[0.]
        sent=[]
        async def sleep(amount):now[0]+=amount
        async def send(data):sent.append(data)
        p=VideoPacer(send,22,lambda:now[0],sleep,smooth=True)
        def packet(ssrc,timestamp,seq):
            return bytes([128,96])+seq.to_bytes(2,'big')+timestamp.to_bytes(4,'big')+ssrc.to_bytes(4,'big')
        p.packet_count=40
        frame=[packet(22,123,i) for i in range(40)]
        for x in frame:await p(x)
        self.assertEqual(sent,frame)
        self.assertAlmostEqual(now[0],.008)
        self.assertLess(p.snapshot()['max_burst_bytes'],len(frame)*12)
        now[0]=.035
        for i in range(40):await p(packet(22,456,40+i))
        await p(packet(33,999,1))
        self.assertEqual(now[0],.035)
        self.assertEqual(p.snapshot()['pacing_waits'],0)
        p.fine=True
        now[0]=.055
        for i in range(40):await p(packet(22,789,80+i))
        self.assertAlmostEqual(now[0],.066)
        self.assertEqual(p.snapshot()['pacing_waits'],7)
        now[0]=.09
        for i in range(40):await p(packet(22,790,120+i))
        self.assertEqual(now[0],.09)

    def test_direct_catalog_hint_does_not_override_search_modes(self):
        for model in ('qwen-audio-3.1-realtime-plus','qwen-audio-3.1-realtime-flash','doubao-seeduplex-3.0'):
            for mode in ('force','smart','off'):
                cfg=dict(model=model,search_mode=mode)
                base=instructions(cfg)
                trial=instructions(cfg,direct_catalog=True)
                self.assertTrue(trial.endswith(base))
                self.assertEqual(trial!=base,mode=='smart' and model.endswith('plus'))
