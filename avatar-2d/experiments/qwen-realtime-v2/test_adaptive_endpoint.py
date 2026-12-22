import asyncio
import unittest

from adaptive_endpoint import AdaptiveEndpoint, classify


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    def test_complete_questions_and_constraints_not_delayed(self):
        for text in ('请给我讲一个故事。','麻烦介绍一下这个城市。','请用一句话介绍北京',
                     '请你告诉我时间','等于几','示例馆在哪里？','只回答数字。','请简短回答',
                     '请只说城市名','我的问题就这些','如果明天下雨应该带什么？','你好'):
            self.assertEqual(classify(text),'normal',text)
        self.assertEqual(classify(''),'fallback')

    def test_dangling_fragments(self):
        for text in ('如果明天下雨','我想','请帮我把','请告诉我','然后','还有','以及','你能解释一下','我想问一下'):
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
