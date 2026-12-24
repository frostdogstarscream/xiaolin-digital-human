import asyncio
import unittest

from adaptive_endpoint import AdaptiveEndpoint, ContinuationGuard, classify, classify_short


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_confirmed_hesitation_margin_does_not_move_ordinary_release(self):
        for margin, verdict, limit in [(False, 'hold', 1240), (True, 'hold', 1360),
                                       (True, 'normal', 520), (True, 'fallback', 520)]:
            async def lookup(_):
                return verdict
            guard = ContinuationGuard(lookup, margin=margin)
            speech = b'\0\x08' * 1600
            for _ in range(4):
                self.assertEqual(guard.feed(speech, True), speech)
            sent = bytearray()
            for ms in range(20, limit+1, 20):
                sent.extend(guard.feed(bytes(640), True))
                await asyncio.sleep(0)
                if 140 <= ms < limit:
                    self.assertEqual(len(sent), 140*32)
            self.assertEqual(sent, bytes(limit*32))
            info = guard.stopped()
            self.assertEqual(info['endpoint_release_ms'], limit)
            self.assertEqual(info['endpoint_holds'], int(verdict=='hold'))
            self.assertFalse(guard.held or guard.tail)
        for options in (dict(short=True),dict(score=lookup)):
            self.assertEqual(ContinuationGuard(margin=True, **options).hold_ms, 1240)

    async def test_protected_resumption_preserves_real_onset_across_all_packet_sizes(self):
        async def dangling(_):
            return 'hold'
        for width in (20,40,80,100):
            for delay in (800,1000,1200,1240,1280,1340):
                guard = ContinuationGuard(dangling, margin=True)
                first = b'\0\x08' * 6400
                quiet = b''.join(bytes([i+1,0])*320 for i in range(delay//20))
                tail = b'\x08\x01' * 1600 + b'\x21\x09' * 1600
                raw = first + quiet + tail
                sent = bytearray()
                for start in range(0, len(raw), width*32):
                    packet = raw[start:start+width*32]
                    sent.extend(guard.feed(packet, True))
                    await asyncio.sleep(0)
                self.assertEqual(sent, first+quiet[:140*32]+quiet[-80*32:]+tail,(width,delay))
                report = guard.stopped()
                self.assertEqual((report['endpoint_holds'],report['endpoint_resumes']), (1,1))
                guard.reset()
                self.assertEqual(guard.feed(bytes(640),False),bytes(640))

    async def test_smart_turn_requires_both_signals_and_preserves_full_pcm(self):
        for verdict,prob,release in [('complete',.99,320),('complete',.2,600),('hold',.99,1240),
                ('normal',.99,600),('complete',None,600),('complete',float('nan'),600)]:
            seen=[]
            async def lookup(pcm):
                seen.append(('asr',len(pcm)//32))
                return verdict
            async def predict(pcm):
                seen.append(('pipecat',len(pcm)//32))
                if prob is None:raise OSError
                return dict(probability=prob,compute_ms=42)
            gate=ContinuationGuard(lookup,short=True,score=predict)
            raw=b'\x00\x10'*320
            for _ in range(420):self.assertEqual(gate.feed(raw,True),raw)
            quiet=b''
            for _ in range(release//20-1):
                quiet+=gate.feed(bytes(640),True)
                await asyncio.sleep(0)
            self.assertCountEqual(seen,[('asr',2400),('pipecat',8000)])
            self.assertEqual(len(quiet),80*32)
            self.assertEqual(quiet+gate.feed(bytes(640),True),bytes(release*32))
            result=gate.stopped()
            self.assertEqual(result['endpoint_release_ms'],release)
            if prob is None:self.assertTrue(result['smart_unavailable'])

    async def test_resume_cancels_both_scorers(self):
        async def stalled(pcm):await asyncio.sleep(30)
        gate=ContinuationGuard(stalled,short=True,score=stalled)
        voice=b'\x00\x10'*320
        for _ in range(20):gate.feed(voice,True)
        for _ in range(10):gate.feed(bytes(640),True)
        await asyncio.sleep(0)
        tasks=[gate.task,gate.score_task]
        self.assertEqual(gate.feed(voice,True),bytes(40*32)+voice)
        await asyncio.gather(*tasks,return_exceptions=True)
        self.assertTrue(all(t.cancelled() for t in tasks))
        self.assertFalse(gate.decision)

    async def test_idle_trim_affects_private_asr_copy_only(self):
        seen=[]
        async def lookup(pcm):
            seen.append(pcm)
            return 'normal'
        gate=ContinuationGuard(lookup)
        for _ in range(400):
            self.assertEqual(gate.feed(bytes(640),False),bytes(640))
        voice=b'\x00\x10'*320
        for _ in range(20):self.assertEqual(gate.feed(voice,True),voice)
        quiet=b''
        for _ in range(26):
            quiet+=gate.feed(bytes(640),True)
            await asyncio.sleep(0)
        self.assertEqual(quiet,bytes(520*32))
        self.assertEqual(seen,[bytes(160*32)+voice*20+bytes(160*32)])
        self.assertEqual(gate.stopped()['endpoint_input_ms'],720)

    async def test_trial_only_releases_confirmed_questions_at_400(self):
        for text,ms in [('能听见吗？',400),('1+1等于几？',400),('太阳从哪边升起？',400),
                        ('徐州热线项目',600),('',600),('我想问一下',1240)]:
            async def lookup(_):return classify_short(text)
            gate=ContinuationGuard(lookup,short=True)
            for _ in range(20):gate.feed(b'\x00\x10'*320,True)
            heard=b''
            for _ in range(ms//20-1):
                heard+=gate.feed(bytes(640),True)
                await asyncio.sleep(0)
            self.assertEqual(len(heard),80*32,text)
            self.assertEqual(heard+gate.feed(bytes(640),True),bytes(ms*32),text)

    async def test_trial_interior_pause_preserves_next_onset(self):
        async def lookup(_):return classify_short('请问徐州热线项目')
        gate=ContinuationGuard(lookup,short=True)
        voice=b'\x00\x10'*320
        for _ in range(20):gate.feed(voice,True)
        for _ in range(23):
            gate.feed(bytes(640),True)
            await asyncio.sleep(0)
        self.assertEqual(gate.feed(voice,True),bytes(40*32)+voice)
        self.assertEqual(gate.stopped()['endpoint_resumes'],1)

    async def test_late_stop_keeps_only_resumed_onset_and_caps_probe(self):
        seen=[]
        async def lookup(pcm):
            seen.append(pcm)
            return 'hold'
        guard=ContinuationGuard(lookup,short=True)
        first=b'\x00\x10'*320
        second=b'\x00\x12'*320
        for _ in range(300):self.assertEqual(guard.feed(first,True),first)
        for _ in range(22):
            guard.feed(bytes(640),True)
            await asyncio.sleep(0)
        self.assertEqual(len(seen[0]),2400*32)
        for _ in range(15):guard.feed(second,True)
        guard.stopped()
        self.assertEqual(guard.tail,second*15)
        for _ in range(62):
            guard.feed(bytes(640),True)
            await asyncio.sleep(0)
        self.assertEqual(seen[1],second*15+bytes(100*32))
        guard.stopped()
        self.assertFalse(guard.tail)

    async def test_kiosk_pause_boundaries_and_no_cross_turn_audio(self):
        for policy,ms in [('hold',960),('normal',460),('fallback',400)]:
            async def lookup(pcm):return policy
            gate=ContinuationGuard(lookup)
            voice=b'\x00\x10'*320
            for _ in range(20):self.assertEqual(gate.feed(voice,True),voice)
            sent=b''
            for _ in range(ms//20):
                sent+=gate.feed(bytes(640),True)
                await asyncio.sleep(0)
            self.assertEqual(len(sent),140*32)
            self.assertEqual(gate.feed(voice,True),bytes(80*32)+voice)
            self.assertEqual(gate.stopped()['endpoint_resumes'],1)
            self.assertFalse(gate.held)
            self.assertEqual(gate.tail,voice)
            gate.reset()
            self.assertFalse(gate.tail)

    async def test_kiosk_asr_unavailable_releases_quiet_before_600ms(self):
        async def lookup(pcm):raise TimeoutError
        guard=ContinuationGuard(lookup)
        for _ in range(10):guard.feed(b'\x00\x10'*640,True)
        quiet=b''
        for _ in range(13):
            quiet+=guard.feed(bytes(1280),True)
            await asyncio.sleep(0)
        self.assertEqual(quiet,bytes(520*32))
        self.assertEqual(guard.stopped()['endpoint_path'],'fallback')

    def test_complete_questions_and_constraints_not_delayed(self):
        for text in ('请给我讲一个故事。','麻烦介绍一下这个城市。','请用一句话介绍北京',
                     '请你告诉我时间','等于几','示例馆在哪里？','只回答数字。','请简短回答这个问题',
                     '请只说城市名','我的问题就这些','如果明天下雨应该带什么？','你好'):
            self.assertEqual(classify(text),'normal',text)
        self.assertEqual(classify(''),'fallback')

    def test_dangling_fragments(self):
        for text in ('如果明天下雨','我想','请帮我把','请告诉我','然后','还有','以及','你能解释一下','我想问一下',
                     '请简短回答。','请你简单地回答一下'):
            self.assertEqual(classify(text),'hold',text)

    async def gate(self, result, ms):
        async def lookup(pcm):
            if result=='timeout':raise TimeoutError
            if result=='stuck':await asyncio.sleep(30)
            return result
        gate=AdaptiveEndpoint(lookup)
        voice=b'\x00\x10'*(16*ms)
        for _ in range(400//ms):
            self.assertEqual(gate.feed(voice,True),voice)
        return gate

    async def test_ordinary_path_exact_bytes_and_cadence(self):
        for ms in (20,40,80):
            for policy in ('normal','fallback','timeout','stuck','fast'):
                gate=await self.gate(policy,ms)
                for j in range(800//ms):
                    block=bytes([j,0])*(16*ms)
                    self.assertEqual(gate.feed(block,True),block)
                    if j*ms==320:await asyncio.sleep(.01)
                result=gate.stopped()
                self.assertNotEqual(result['endpoint_path'],'hold')
                self.assertEqual(result['endpoint_wait_ms'],600)

    async def test_only_hold_after_decision_and_no_synthetic_audio(self):
        for ms in (20,40,80):
            gate=await self.gate('hold',ms)
            pause=b'\x12\x00'*(16*ms)
            for _ in range(160//ms):self.assertEqual(gate.feed(pause,True),pause)
            await asyncio.sleep(.01)
            for _ in range(960//ms-1):self.assertFalse(gate.feed(pause,True))
            self.assertEqual(gate.feed(pause,True),b'\x12\x00'*7040)
            info=gate.stopped()
            self.assertEqual(info['endpoint_wait_ms'],1120)
            self.assertEqual(info['endpoint_holds'],1)

    async def test_continuation_retains_onset_and_cancels_hold(self):
        gate=await self.gate('hold',40)
        pause=bytes(1280)
        for _ in range(4):gate.feed(pause,True)
        await asyncio.sleep(.01)
        for _ in range(18):self.assertFalse(gate.feed(pause,True))
        mixed=pause[:640]+b'\x00\x10'*320
        self.assertEqual(gate.feed(mixed,True),pause*2+mixed)
        self.assertFalse(gate.decision)
        self.assertIsNone(gate.task)
        self.assertEqual(gate.resume_count,1)
        self.assertEqual(gate.stopped()['endpoint_holds'],1)
        self.assertEqual(len(gate.tail),0)

    async def test_late_hold_never_adds_more_than_normal_quiet_pcm(self):
        for ms in (20,40,80):
            gate=await self.gate('hold',ms)
            quiet=bytes(32*ms)
            chunks=[gate.feed(quiet,True) for _ in range(320//ms)]
            await asyncio.sleep(.01)
            chunks.extend(gate.feed(quiet,True) for _ in range(800//ms))
            self.assertEqual(sum(map(len,chunks)),600*32)
            self.assertEqual(len(chunks[-1]),280*32)
            self.assertEqual(gate.stopped()['endpoint_holds'],1)

    async def test_no_late_retroactive_hold(self):
        gate=await self.gate('hold',40)
        block=bytes(1280)
        for _ in range(9):
            self.assertEqual(gate.feed(block,True),block)
        await asyncio.sleep(.01)
        for _ in range(6):
            self.assertEqual(gate.feed(block,True),block)
        self.assertEqual(gate.stopped()['endpoint_holds'],0)

    async def test_reset_cancels_stale_lookup(self):
        gate=await self.gate('stuck',40)
        for _ in range(4):gate.feed(bytes(1280),True)
        task=gate.task
        gate.reset()
        await asyncio.gather(task,return_exceptions=True)
        self.assertTrue(task.cancelled())
        self.assertEqual(gate.feed(bytes(1280),False),bytes(1280))
