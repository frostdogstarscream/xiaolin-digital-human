"""Golden contracts recorded before M1 against the uncommitted P0 worktree."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import capabilities as cap
import gateway50 as gw


class HostCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = cap.Settings(Path(tmp.name), default_vad_ms=600)
        self.router = cap.Router(self.settings, None)
        self.router.embed = AsyncMock(return_value=('test', [1., 0.]))
        self.router.post = AsyncMock(return_value={'results': [{'index': 0, 'relevance_score': .9}]})
        self.enterContext(patch.object(cap, 'credentials', return_value={'dashscope_api_key': 'fake'}))
        self.enterContext(patch.object(gw, 'credentials', return_value={}))
        self.g = object.__new__(gw.Gateway)
        self.g.settings = self.settings
        self.g.router = self.router
        self.g.dlog = Mock()
        self.g.active_persona_prompt = lambda aid: ''
        self.g.env_context = lambda: ''
        self.g.mcp_catalog = []
        self.g.refresh_fay_state = AsyncMock()
        self.g.fay_summary = lambda aid: {}
        self.s = gw.Session(self.g, SimpleNamespace(closed=False, send_json=AsyncMock()), 'visitor')
        self.g.owner = self.s
        self.s.refresh_instruction = AsyncMock()
        self.store = self.router.store

    def request(self, method, identifier='', **data):
        return SimpleNamespace(method=method, headers={'X-Demo-Session': self.s.id},
                               query={}, match_info={'identifier': identifier},
                               json=AsyncMock(return_value=data))


class OriginalContracts(HostCase):
    async def test_manage_and_query(self):
        r = await self.g.capabilities_api(self.request('POST', title='doc', content='a'*701))
        result = json.loads(r.text)
        self.assertEqual(set(result), {'ids', 'avatar_id'})
        ids = result['ids']
        self.assertEqual(len(set(ids)), 2)
        rows = {r['id']: r for r in self.store.rows('knowledge', 'visitor')}
        self.assertEqual([(rows[i]['title'], len(rows[i]['content'])) for i in ids],
                         [('doc · 1', 700), ('doc · 2', 51)])
        summary = json.loads((await self.g.capabilities_api(self.request('GET'))).text)
        self.assertEqual(set(summary), {'avatar_id','namespace','counts','knowledge_documents',
                                        'audit','embedding_model','rerank_model','fay'})
        self.assertEqual(summary['counts'], {'knowledge': 2, 'memory': 0})
        deleted = await self.g.delete_knowledge(self.request('DELETE', ids[1]))
        self.assertEqual(json.loads(deleted.text), {'deleted': True})
        await self.s.refresh_lookups('xiaolin')
        turn = self.s.begin_turn('question')
        args = dict(attendance='skip', gesture='idle', knowledge_query='q')
        reply = await self.router.coordinate(turn, args, lambda value: value)
        self.assertEqual(set(reply), {'coordinated','attendance','gesture','knowledge','memory','web'})
        self.assertEqual(reply['knowledge'], dict(status='ok', embedding_calls=1, rerank_calls=1,
                         matches=[dict(id=ids[0], title='doc · 1', content='a'*700, score=.9)]))
        self.assertEqual(reply['memory'], {'status':'not_requested','matches':[]})
        self.assertEqual((self.router.embed.await_count, self.router.post.await_count), (3, 1))

    async def test_empty_tools_and_visibility(self):
        self.store.put('memory', 'another', 'private', 'private', 'test', [1., 0.], 'x')
        await self.s.refresh_lookups('xiaolin')
        fn = self.s.active_tools()[0]['function']
        self.assertEqual(fn['parameters']['required'], ['attendance', 'gesture'])
        self.assertNotIn('knowledge_query', json.dumps(fn))
        self.assertNotIn('memory_query', self.s.current_instruction())
        self.assertIn(cap.EMPTY_KNOWLEDGE_RULE, self.s.current_instruction())
        turn = self.s.begin_turn('question')
        value = await self.router.search('memory','q','visitor',turn)
        self.assertEqual(value, dict(status='empty',matches=[],embedding_calls=0,rerank_calls=0))
        self.router.embed.assert_not_awaited()
        self.router.post.assert_not_awaited()
        self.store.put('knowledge', cap.DEFAULT_ADMIN_USER, 'shared', 'public', 'test', [1., 0.])
        await self.s.refresh_lookups('xiaolin')
        self.assertEqual(self.s.lookups, dict(knowledge=True, memory=False))

    async def test_completed_and_duplicate(self):
        turn = self.s.begin_turn('question')
        turn['completed'] = True
        for _ in range(2):
            await self.router.remember(turn,'answer')
        rows = self.store.rows('memory','visitor')
        self.assertEqual([r['content'] for r in rows], ['用户：question\n小霖：answer'])
        self.assertEqual(rows[0]['turn_id'], turn['id'])

    async def test_unmatched_and_filtered(self):
        self.store.put('knowledge','visitor','a','text','test',[0.,1.])
        turn = self.s.begin_turn('q')
        query = ('knowledge','q','visitor',turn)
        self.assertEqual(await self.router.search(*query),
                         dict(status='no_match',matches=[],embedding_calls=1,rerank_calls=0))
        self.store.put('knowledge','visitor','b','text','test',[1.,0.])
        self.router.post.return_value['results'][0]['relevance_score'] = .149
        self.assertEqual(await self.router.search(*query),
                         dict(status='ok',matches=[],embedding_calls=1,rerank_calls=1))

    async def test_modes(self):
        self.settings.value['dialogue_mode'] = 'fay_agent'
        self.assertTrue(self.s.begin_turn('q')['skip_local_memory'])
        if 'peizong' in cap.AVATARS:
            self.settings.value['avatar_id'] = 'peizong'
            self.assertFalse(self.s.begin_turn('q')['skip_local_memory'])
        self.s.validation = True
        self.assertTrue(self.s.begin_turn('q')['skip_local_memory'])
        self.assertEqual(self.s.active_tools(), [])
