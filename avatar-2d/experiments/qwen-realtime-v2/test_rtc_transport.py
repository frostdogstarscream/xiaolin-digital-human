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
    def test_deadline_isolated_from_other_relay_trials_and_activated_hosts(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            env={'AVATAR_RTC_'+k:v for k,v in dict(
                TRIAL='b3',SLICE='1',RELAY_RECOVERY='1',PEER_DEADLINE='1').items()}
            def policy(studio=True,host='192.0.2.1',**flags):
                overrides={'AVATAR_RTC_'+k:v for k,v in flags.items()}
                return TransportPolicy.resolve(bundle_host=host,studio=studio,env={**env,**overrides},root=root)
            self.assertNotIn('peer_deadline',policy().summary())
            (root/'.validating').touch()
            self.assertTrue(policy().summary()['peer_deadline'])
            self.assertFalse(policy(studio=False).peer_deadline)
            self.assertFalse(policy(TRIAL='',PEER_DEADLINE='1').peer_deadline)
            for flag in (dict(host=None),dict(PATH_PROOF='1'),dict(STATS_TIMEOUT='1'),
                         dict(STANDBY_RELEASE='1'),dict(RELAY_RECOVERY=''),dict(SLICE='0'),
                         dict(PEER_DEADLINE='2'),dict(MAIN='6800'),dict(SMALL='1')):
                with self.subTest(flag=flag),self.assertRaises(ValueError):
                    policy(**flag)
            (root/'activated.json').touch()
            self.assertNotIn('peer_deadline',policy().summary())

    def test_confirmed_retirement_only_with_independent_relay_recovery_probe(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            env={'AVATAR_RTC_TRIAL':'b3','AVATAR_RTC_RELAY_RECOVERY':'1',
                 'AVATAR_RTC_SLICE':'1','AVATAR_RTC_STANDBY_RELEASE':'1'}
            def policy(**extra):
                return TransportPolicy.resolve(bundle_host=None,studio=True,env={**env,**extra},root=root)
            self.assertFalse(policy().standby_release)
            (root/'.validating').touch()
            self.assertTrue(policy().summary()['standby_release'])
            for key,v in [('STATS_TIMEOUT','1'),('RELAY_RECOVERY',''),('SLICE','0'),
                          ('STANDBY_RELEASE','yes'),('RATE_METER','1'),('MAIN','6800')]:
                with self.assertRaises(ValueError):
                    policy(**{'AVATAR_RTC_'+key:v})
            (root/'activated.json').touch()
            self.assertNotIn('standby_release',policy().summary())

    def test_only_isolated_slice_may_probe_udp_relay(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            env={'AVATAR_RTC_TRIAL':'b3','AVATAR_RTC_RELAY_RECOVERY':'1','AVATAR_RTC_SLICE':'1'}
            def policy(studio=True,**extra):
                return TransportPolicy.resolve(bundle_host=None,studio=studio,env={**env,**extra},root=root)
            self.assertNotIn('relay_recovery',policy().summary())
            (root/'.validating').touch()
            self.assertEqual(policy().summary()['relay_recovery'],True)
            self.assertFalse(policy(False).relay_recovery)
            self.assertFalse(policy(AVATAR_RTC_TRIAL='stable').relay_recovery)
            for key,value in [('SLICE','0'),('BUFFER','align'),('REPAIR_METER','1'),('RELAY_START','5m'),
                              ('YIELD','1'),('TX_TRACE','1'),('SMALL','1'),('RELAY_RECOVERY','auto')]:
                with self.assertRaises(ValueError):
                    policy(**{'AVATAR_RTC_'+key:value})
            (root/'activated.json').touch()
            self.assertNotIn('relay_recovery',policy().summary())

    def test_tcp_buffer_policy_is_absent_outside_inactive_b3(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            env={'AVATAR_RTC_TRIAL':'b3','AVATAR_RTC_BUFFER':'1'}
            def policy():
                return TransportPolicy.resolve(bundle_host=None,studio=True,env=env,root=root).summary()
            self.assertNotIn('tcp_buffer',policy())
            (root/'.validating').touch()
            self.assertEqual(policy()['tcp_buffer'],'hold')
            env['AVATAR_RTC_BUFFER']='fixed'
            self.assertEqual(policy()['tcp_buffer'],'fixed')
            env['AVATAR_RTC_BUFFER']='align'
            with self.assertRaises(ValueError):
                policy()
            env['AVATAR_RTC_SLICE']='1'
            self.assertEqual(policy()['tcp_buffer'],'align')
            for key,value in (('AVATAR_RTC_SMALL','1'),('AVATAR_RTC_TX_TRACE','1'),
                              ('AVATAR_RTC_YIELD','1'),('AVATAR_RTC_RELAY_START','5m')):
                env[key]=value
                with self.assertRaises(ValueError):
                    policy()
                del env[key]
            env['AVATAR_RTC_BUFFER']='invalid'
            with self.assertRaises(ValueError):
                policy()
            (root/'activated.json').touch()
            self.assertNotIn('tcp_buffer',policy())

    def test_slicing_requires_opt_in_b3_and_validation_environment(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            env={'AVATAR_RTC_TRIAL':'b3','AVATAR_RTC_SLICE':'1'}
            def resolve(studio=True):
                return TransportPolicy.resolve(bundle_host=None,studio=studio,env=env,root=root).summary()
            self.assertNotIn('slice_tcp',resolve())
            (root/'.validating').touch()
            self.assertTrue(resolve()['slice_tcp'])
            self.assertNotIn('slice_tcp',resolve(False))
            env['AVATAR_RTC_TRIAL']='stable'
            self.assertNotIn('slice_tcp',resolve())
            env['AVATAR_RTC_TRIAL']='b3'
            (root/'activated.json').touch()
            self.assertNotIn('slice_tcp',resolve())

    async def test_tcp_only_smaller_bursts_do_not_delay_audio_or_repair(self):
        now=[.01]
        sent=[]
        async def send(pkt):
            sent.append(pkt)
        async def sleep(delay):
            now[0]+=delay
        p=VideoPacer(send,11,lambda: now[0],sleep,smooth=True)
        p.fine=p.slice_tcp=True
        p.packet_count=36
        async def frame(index,route,delta=.02):
            now[0]=index*.02+delta
            if route is not None:
                p.observe_path({'route_id':route})
            start=now[0]
            for i in range(36):
                pkt=bytearray(self.rtp(11,index*36+i))
                pkt[4:8]=index.to_bytes(4,'big')
                await p(bytes(pkt))
                if i==12:
                    before=now[0]
                    await p(self.rtp(22,index))
                    await p(self.rtp(33,index))
                    self.assertEqual(now[0],before)
            self.assertLessEqual(now[0]-start,.01401)
            return p.snapshot()
        direct=await frame(1,1)
        relay=await frame(2,2)
        tcp=await frame(3,3)
        self.assertEqual(direct['tcp_sliced_frames']+relay['tcp_sliced_frames'],0)
        self.assertEqual(tcp['tcp_sliced_frames'],1)
        self.assertLess(tcp['max_burst_bytes'],relay['max_burst_bytes'])
        self.assertEqual((await frame(4,None))['tcp_sliced_frames'],1)
        self.assertEqual((await frame(5,1))['tcp_sliced_frames'],0)
        await frame(6,3)
        self.assertEqual((await frame(100,None))['tcp_sliced_frames'],0)
        self.assertEqual((await frame(101,None))['tcp_sliced_frames'],0)
        self.assertEqual(len(sent),8*38)

    async def test_small_tcp_trial_only_splits_three_to_nine_on_fresh_feedback(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            env={'AVATAR_RTC_TRIAL':'b3','AVATAR_RTC_SMALL':'1'}
            def policy():
                return TransportPolicy.resolve(bundle_host=None,studio=True,env=env,root=root)
            (root/'.validating').touch()
            self.assertFalse(policy().small_tcp)
            env['AVATAR_RTC_SLICE']='1'
            self.assertTrue(policy().summary()['small_tcp'])
            (root/'activated.json').touch()
            self.assertNotIn('small_tcp',policy().summary())

        async def trial(count, route=3, enabled=True, age=0, late=0, oversleep=0):
            now=[.02]
            actual, expected = [], []
            async def send(packet):
                actual.append(packet)
            async def sleep(delay):
                now[0]+=delay+oversleep
            p=VideoPacer(send,11,lambda:now[0],sleep,smooth=True)
            p.fine=p.slice_tcp=True
            p.small_tcp=enabled
            p.observe_path({'route_id':route})
            now[0]+=age
            p.last_frame=now[0]-.020-late
            start=now[0]
            p.packet_count=count
            for i in range(count):
                packet=self.rtp(11,i)+bytes(1188)
                expected.append(packet)
                await p(packet)
                # Audio and repair packets keep their timing.
                for kind in (22,33):
                    instant=now[0]
                    packet=self.rtp(kind,i)
                    expected.append(packet)
                    await p(packet)
                    self.assertEqual(now[0],instant)
            self.assertEqual(expected,actual)
            stats=p.snapshot()
            self.assertEqual(p.snapshot()['tcp_small_frames'],0)
            return now[0]-start,stats
        for count in range(3,10):
            elapsed,stats=await trial(count)
            self.assertAlmostEqual(elapsed,count*.001)
            self.assertEqual(stats['tcp_small_spread'],1)
            self.assertEqual(stats['tcp_small_frames'],1)
            self.assertLessEqual(stats['max_burst_bytes'],2400)
        for kwargs in [dict(route=0),dict(route=1),dict(route=2),dict(enabled=False),
                       dict(age=1.8),dict(late=.010)]:
            elapsed,stats=await trial(9,**kwargs)
            self.assertEqual((elapsed,stats['tcp_small_spread']),(0,0))
        for count in (1,2,10,25,51):
            self.assertEqual(await trial(count),await trial(count,enabled=False))
        elapsed,stats=await trial(9,oversleep=.015)
        self.assertEqual(stats['pacing_waits'],1)
        self.assertLess(elapsed,.018)

    async def test_sender_close_records_trace_only_and_includes_unsampled_tail(self):
        from performance_monitor import PerformanceMonitor
        async def send(pkt):
            return len(pkt)
        pc,transport=self.install_trace(send)
        monitor=PerformanceMonitor(Path('.'))
        with patch('performance_monitor.enqueue') as log:
            other,_=self.install_trace(send,False)
            monitor.finish_transport(other.video_pacer)
            log.assert_not_called()
            await transport._send_rtp(self.rtp(11,65535))
            first=pc.video_pacer.snapshot()
            self.assertEqual(first['tx_video_total'],1)
            monitor.last=pc.video_pacer.clock()
            await transport._send_rtp(self.rtp(11,0))
            monitor.finish_transport(pc.video_pacer)
            target,tail=log.call_args.args
            self.assertEqual(target.parent.name,'validation-timing')
            self.assertEqual(tail['tx_video_bytes'],12)
            self.assertEqual(tail['tx_video_total'],2)
            self.assertEqual(tail['tx_video_completed'],1)
            self.assertEqual(tail['tx_final'],1)
            self.assertGreaterEqual(tail['feedback_gap_ms'],0)
            self.assertNotIn('ssrc',tail)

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
            meter = dict(AVATAR_RTC_TRIAL='b3', AVATAR_RTC_REPAIR_METER='1', AVATAR_RTC_SLICE='1')
            def metered(**additional):
                return TransportPolicy.resolve(studio=True, bundle_host=None, root=root,
                                               env={**meter, **additional})
            self.assertTrue(metered().repair_meter)
            self.assertFalse(metered().yield_repeats)
            self.assertTrue(metered(AVATAR_RTC_YIELD='1').yield_repeats)
            for bad in (dict(AVATAR_RTC_SLICE='0'), dict(AVATAR_RTC_REPAIR_METER='x'),
                        dict(AVATAR_RTC_SMALL='1'), dict(AVATAR_RTC_RELAY_START='5m'),
                        dict(AVATAR_RTC_BUFFER='fixed'), dict(AVATAR_RTC_TX_TRACE='1')):
                with self.assertRaises(ValueError):
                    metered(**bad)
            env['AVATAR_RTC_TRIAL'] = 'stable'
            self.assertFalse(policy().yield_repeats)
            env['AVATAR_RTC_TRIAL'] = 'b3'
            (root/'activated.json').touch()
            self.assertFalse(policy().yield_repeats)
            self.assertFalse(metered().repair_meter)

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
