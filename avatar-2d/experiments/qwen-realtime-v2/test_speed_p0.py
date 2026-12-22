"""Offline P0 latency, isolation, asynchronous refresh and telemetry tests."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

import gateway50 as gw
import capabilities as cap
import reply_trace
from provider import QwenConnection


class FastPathTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = cap.Settings(Path(folder.name), default_vad_ms=600)
        self.router = cap.Router(self.settings, None)
        self.store = self.router.store
        self.gateway = SimpleNamespace(settings=self.settings, router=self.router,
            active_persona_prompt=lambda aid: '', mcp_catalog=[], dlog=Mock())
        self.session = gw.Session(self.gateway, SimpleNamespace(closed=False), 'visitor')

    async def test_scope_and_invalidation(self):
        s = self.session
        self.store.put('knowledge', 'another', 'k', 'private', 'model', [1])
        self.store.put('memory', cap.DEFAULT_ADMIN_USER, 'm', 'private', 'model', [1], 't')
        await s.refresh_lookups('xiaolin')
        schema = s.active_tools()[0]['function']
        for name in ('knowledge_query', 'memory_query'):
            self.assertNotIn(name, json.dumps(schema))
            self.assertNotIn(name, s.current_instruction())
        self.assertIn('web_query', schema['parameters']['properties'])
        self.assertIn('禁止调用', schema['description'])
        self.assertIn(cap.EMPTY_KNOWLEDGE_RULE, s.current_instruction())
        self.assertNotIn(cap.MEMORY_RULE, s.current_instruction())
        shared = self.store.put('knowledge', cap.DEFAULT_ADMIN_USER, 'k', 'shared', 'model', [1])
        await s.refresh_lookups('xiaolin')
        self.assertIn('knowledge_query', s.current_instruction())
        self.assertNotIn(cap.EMPTY_KNOWLEDGE_RULE, s.current_instruction())
        self.assertNotIn('memory_query', s.current_instruction())
        self.store.delete(shared)
        await s.refresh_lookups('xiaolin')
        self.assertNotIn('knowledge_query', s.current_instruction())
        self.assertIn('knowledge_query', cap.COORDINATOR['function']['parameters']['required'])

    async def test_first_memory_still_written_and_tool_appears(self):
        s = self.session
        await s.refresh_lookups('xiaolin')
        self.router.embed = AsyncMock(return_value=('model', [1]))
        s.provider = AsyncMock()
        turn = s.begin_turn(text='sample')
        await s.remember(turn, 'answer')
        self.assertTrue(s.lookups['memory'])
        self.assertIn(cap.MEMORY_RULE, s.current_instruction())
        self.assertIn('memory_query', s.provider.send.await_args.kwargs['session']['instructions'])
        self.assertFalse(self.store.available('another')['memory'])

    async def test_omitted_fields_and_empty_search(self):
        await self.session.refresh_lookups('xiaolin')
        turn = self.session.begin_turn()
        turn['trace'] = SimpleNamespace(data={})
        self.router.embed = AsyncMock()
        args = dict(attendance='skip', gesture='idle')
        result = await self.router.coordinate(turn, args, lambda x:x)
        self.assertEqual(result['knowledge']['status'], 'not_requested')
        result = await self.router.coordinate(turn, dict(args, knowledge_query='test'), lambda x:x)
        self.assertEqual(result['knowledge']['status'], 'empty')
        self.router.embed.assert_not_awaited()
        self.assertEqual(turn['trace'].data['knowledge_rows'], 0)
        self.assertIn('knowledge_sql_ms', turn['trace'].data)
        self.assertNotIn('test', json.dumps(turn['trace'].data))
        with self.assertRaises(ValueError):
            await self.router.coordinate(turn, dict(args, unknown=''), lambda x:x)

    async def test_read_and_rerank_timings(self):
        self.store.put('knowledge', 'visitor', 'k', 'document', 'test', [1])
        self.router.embed = AsyncMock(return_value=('test',[1]))
        self.router.post = AsyncMock(return_value={'results':[{'index':0,'relevance_score':.9}]})
        turn = self.session.begin_turn()
        turn['trace'] = SimpleNamespace(data={})
        with patch.object(cap, 'credentials', return_value={'dashscope_api_key':'test'}):
            result = await self.router.search('knowledge', 'test', 'visitor', turn)
        self.assertEqual(result['status'], 'ok')
        for field in ('sql', 'embed', 'rank', 'rerank'):
            self.assertGreaterEqual(turn['trace'].data['knowledge_'+field+'_ms'], 0)

    async def test_fay_single_flight_and_force(self):
        g = gw.Gateway.__new__(gw.Gateway)
        g.fay_sync_lock = asyncio.Lock()
        g.fay_synced_at = time.monotonic() - 60
        g.http = None
        g.mcp_catalog = ['cached']
        g.fay_summary = lambda: g.mcp_catalog
        gate = asyncio.Event()
        started = asyncio.Event()
        async def delayed(_):
            started.set()
            await gate.wait()
            return None, None, None
        with patch.object(gw, 'fetch_persona', side_effect=delayed) as p, \
             patch.object(gw, 'fetch_mcp_tools', return_value=['new']) as m, \
             patch.object(gw, 'get_fay_run_status', return_value=False) as r:
            for _ in range(4):
                self.assertEqual(await asyncio.wait_for(g.refresh_fay_state(5), .5), ['cached'])
            self.assertIsNotNone(g.fay_refresh_task)
            await asyncio.wait_for(started.wait(), 1)
            for mock in (p, m, r):
                mock.assert_awaited_once()
            gate.set()
            await g.fay_refresh_task
            self.assertEqual(await g.refresh_fay_state(5), ['new'])
            await g.refresh_fay_state(0)
            self.assertEqual(p.await_count, 2)

    async def test_no_live_vad_update_after_audio(self):
        self.settings.update({'vad_silence_ms':300})
        c = QwenConnection(vad_silence_ms=600)
        c.ws = AsyncMock()
        self.assertTrue(await c.update_vad(.65,600))
        c.ws.send.assert_not_awaited()
        await c.send('input_audio_buffer.append',audio='')
        self.assertFalse(await c.update_vad(.65,300))
        self.assertEqual(c.vad_silence_ms,600)
        c.ws.send.assert_awaited_once()

    async def test_browser_allowlist_dedup_and_slow_stage(self):
        t = time.monotonic()
        trace = reply_trace.ReplyTrace(self.settings.directory, self.session.begin_turn(),
            'test', False, t, t, {'_frame_at':t})
        trace.data.update(created_arrival_ms=10, tool_args_at_ms=100, resume_at_ms=200)
        trace.created({'response':{'id':'a'}},t+.45)
        trace.finish('first_pcm',t+.9,{'_frame_at':t+.9})
        self.assertEqual(reply_trace.slow_stage(trace.data),'second_response')
        trace.browser({'tail_to_reply_ms':True})
        trace.browser({'tail_to_reply_ms':1210, 'unexpected':'secret'})
        trace.browser({'tail_to_reply_ms':2000})
        await reply_trace.drain()
        for name in ('browser','slow-browser'):
            data=json.loads((trace.path/(name+'.jsonl')).read_text())
            self.assertNotIn('unexpected', data)
            self.assertEqual(data['tail_to_reply_ms'],1210)
            self.assertEqual(data['resumed_created_at_ms'],450)
