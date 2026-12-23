import asyncio
import os
import unittest
from unittest.mock import patch, AsyncMock

from adaptive_endpoint import SeedEndpoint
from seeduplex import SeedConnection, ASR, overlap_intent


class StreamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.p = SeedConnection()
        self.p.duplex = True
        self.p.playing_reference = lambda: None
        self.p._send = AsyncMock()

    def push(self, kind, **data):
        self.p.convert(dict(type=kind, **data))
        result = list(self.p.pending)
        self.p.pending.clear()
        return result

    def start(self, rid):
        self.push('response.output_text.delta', response_id=rid, delta='答')
        self.push('response.output_audio.started', response_id=rid)

    async def test_late_events_and_repeated_cancel(self):
        for old, new in [('a','b'),('b','c')]:
            if not self.p.rid:
                self.start(old)
            await self.p.send('response.cancel',owner=old)
            self.assertFalse(self.push('response.output_audio.delta',delta='AAAA'))
            self.push(ASR+'started', item_id=new)
            self.start(new)
            for kind in ('response.output_text.done','response.output_audio.done',
                         'response.output_audio.delta','response.function_call_arguments.done',
                         'response.done','response.canceled'):
                self.assertFalse(self.push(kind,response_id=old))
            self.assertFalse(self.push('response.canceled'))
            self.assertFalse(self.push('response.done'))
            self.assertEqual(self.push('response.output_audio.delta',delta='AAAA')[0]['response_id'],new)
            await self.p.send('response.cancel',owner=old)
            self.assertEqual(self.p.rid,new)
        self.assertEqual(self.p._send.await_count,2)

    async def test_terminal_and_replay(self):
        self.start('r')
        self.push('response.output_audio.done',response_id='r')
        self.assertFalse(self.push('response.output_audio.delta',delta='AAA='))
        self.assertEqual(self.push('response.done')[0]['response']['id'],'r')
        self.assertFalse(self.push('response.done'))
        self.assertFalse(self.push('response.output_audio.started',response_id='r'))

    async def test_overlap(self):
        self.p.playing_reference=lambda:'请听小兔子的故事'
        self.start('r')
        for n,word in enumerate(('嗯嗯','好的','小兔子的故事')):
            self.assertFalse(self.push(ASR+'started',item_id=str(n)))
            self.assertFalse(self.push(ASR+'delta',item_id=str(n),delta=word))
            self.assertFalse(self.push(ASR+'completed',item_id=str(n),text=word))
            self.assertEqual(self.p.rid,'r')
        self.push(ASR+'started',item_id='z')
        self.assertFalse(self.push(ASR+'completed',item_id='0',text='旧'))
        self.assertTrue(self.push(ASR+'delta',item_id='z',delta='等等')[0]['overlap'])
        self.assertFalse(self.push('response.output_audio.delta',delta='AAA='))
        self.assertEqual(len(self.push(ASR+'completed',item_id='z',text='等等')),2)
        self.assertFalse(self.push(ASR+'started',item_id='z'))

    async def test_isolation(self):
        self.start('a')
        self.p.tool_results.append('old')
        self.push(ASR+'started',item_id='2')
        self.assertFalse(self.p.tool_results)
        self.assertFalse(self.push('response.output_audio.started',response_id='a'))
        self.assertEqual(overlap_intent('停','正在为您介绍'),'interrupt')

    async def test_endpoint(self):
        p=self.p
        candidate=SeedEndpoint(p, AsyncMock(return_value='complete'))
        p.item='x'
        candidate.silent=480*32
        await candidate.check(candidate.seq,'x',b'')
        await candidate.check(candidate.seq,'x',b'')
        p._send.assert_awaited_once_with('input_audio_buffer.commit')
        candidate.reset()
        p._send.reset_mock()
        old=candidate.seq
        candidate.feed(b'\x00\x20'*320)
        candidate.silent=480*32
        await candidate.check(old,'x',b'')
        await candidate.check(candidate.seq,'y',b'')
        p.buffer.extend(bytes(3840))
        await candidate.check(candidate.seq,'x',b'')
        p._send.assert_not_called()

    async def test_timeout_and_resume(self):
        future=asyncio.Event()
        async def recognize(pcm):
            await future.wait()
            return 'complete'
        p=self.p
        p.item='x'
        ep=SeedEndpoint(p,recognize)
        p.endpoint=ep
        for i in range(16):ep.feed(b'\x00\x20'*320)
        for i in range(10):ep.feed(bytes(640))
        task=ep.task
        self.assertIsNotNone(task)
        self.push(ASR+'completed',item_id='x',text='好')
        future.set()
        await asyncio.gather(task,return_exceptions=True)
        self.assertFalse(ep.pcm)
        p._send.assert_not_called()

    async def test_recover_only_idle_digital_silence(self):
        c = self.p
        c.live = True
        for _ in range(7):
            c.append_pcm(bytes(640))
        self.assertEqual(len(c.buffer), 1280)
        c.item = 'speech'
        c.append_pcm(bytes(640))
        c.item = None
        c.append_pcm(bytes(640), history=True)
        quiet = b'\x01\0' * 320
        c.append_pcm(quiet)
        c.append_pcm(bytes(640))
        self.assertEqual(bytes(c.buffer), bytes(2560) + quiet + bytes(640))

    async def test_silence_only(self):
        with patch.dict(os.environ,XIAOLIN_SEED_LIVE='1',XIAOLIN_SEED_STATS='1'):
            c=SeedConnection()
        c.append_pcm(bytes(6400),history=True)
        c.append_pcm(bytes(640))
        c.append_pcm(b'\x01\0'*320)
        self.assertEqual(len(c.buffer),7040)
        self.assertEqual(c.clock.marks['idle_recovered_ms'],20)
        self.assertEqual(c.clock.marks['history_ms'],200)
        await c.send('input_audio_buffer.clear')
        self.assertFalse(c.buffer)
