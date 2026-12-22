import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
import capabilities as cap
import gateway50 as gw
import fay_bridge as fay
import test_contract
from knowledge_bridge import Principal

GRANTS = frozenset({"knowledge_read","knowledge_manage","shared_read","memory_read","memory_write"})


class BridgeMixin:
    knowledge = memory = "sdk_sqlite"

    def setUp(self):
        super().setUp()
        self.identity = Principal('visitor', GRANTS)
        self.g.knowledge_backends = {aid: dict(knowledge_backend=self.knowledge,memory_backend=self.memory)
                                     for aid in cap.AVATARS}
        self.g.identity_resolver = lambda sid,aid: self.identity if sid == self.s.id else None
        self.g.configure_knowledge()
        self.bridge = self.router.knowledge_bridge
        self.addAsyncCleanup(self.bridge.sdk.close)


class BothSDK(BridgeMixin,test_contract.OriginalContracts):
    pass


class KnowledgeOnly(BridgeMixin,test_contract.OriginalContracts):
    memory = "legacy"


class MemoryOnly(BridgeMixin,test_contract.OriginalContracts):
    knowledge = "legacy"


class GuardedRollback(BridgeMixin,test_contract.OriginalContracts):
    knowledge = memory = "legacy"


class HostIntegration(BridgeMixin,test_contract.HostCase):
    async def test_rollback_preserves_identity_guards(self):
        key = self.store.put('knowledge',cap.DEFAULT_ADMIN_USER,'shared','public','test',[1.,0.])
        self.identity = Principal('anon',GRANTS,kind='visitor')
        await self.bridge.sdk.close()
        self.g.knowledge_backends = {}
        self.g.configure_knowledge()
        guarded = self.router.knowledge_bridge
        self.addAsyncCleanup(guarded.sdk.close)
        self.assertFalse(guarded.enabled("xiaolin","knowledge"))
        self.assertFalse(guarded.enabled("xiaolin","memory"))
        with self.assertRaises(web.HTTPNotFound):
            await self.g.delete_knowledge(self.request("DELETE",key))
        turn = self.s.begin_turn("question")
        turn["completed"] = True
        await self.router.remember(turn,"answer")
        self.router.embed.assert_not_awaited()
        self.assertTrue(self.store.available("visitor")["knowledge"])

    async def test_sdk_memory_recall_and_switch(self):
        turn = self.s.begin_turn("question")
        turn["completed"] = True
        await self.router.remember(turn,"answer")
        self.settings.value.update(model=gw.SEED_MODEL,revision=2)
        await self.s.refresh_lookups("xiaolin")
        t = self.s.begin_turn("question")
        found = await self.router.search("memory","question","forged",t)
        self.assertEqual(found["matches"][0]["content"],"用户：question\n小霖：answer")
        self.identity = Principal("other",GRANTS)
        await self.s.refresh_lookups("xiaolin")
        self.assertFalse(self.s.lookups["memory"])
        t = self.s.begin_turn("question")
        self.assertEqual((await self.router.search("memory","q","visitor",t))["status"],"empty")

    async def test_startup_fails_closed(self):
        self.g.identity_resolver = None
        with self.assertRaises(ValueError):
            self.g.configure_knowledge()
        self.g.settings.directory = self.settings.directory / "missing"
        with self.assertRaisesRegex(RuntimeError, "database missing"):
            await self.g.startup(None)
        self.assertFalse(self.g.settings.directory.exists())

    async def test_revoke_while_provider_receives_tool_result(self):
        t = self.s.begin_turn("question")
        provider = self.s.provider = AsyncMock()
        async def revoke(*args,**kwargs):
            self.identity = None
        provider.send.side_effect = revoke
        result = asyncio.sleep(0,result={"coordinated":True})
        await self.s.continue_tools(dict(turn=t,calls=[dict(task=result,call_id="x")]),provider)
        self.assertEqual(provider.send.await_count,1)
        self.assertEqual(provider.send.await_args.args[0],"conversation.item.create")

    async def test_revoke_before_memory_commit(self):
        t = self.s.begin_turn("question")
        t['completed'] = True
        async def embed(*args):
            self.identity = Principal("visitor",GRANTS,version=1)
            return "model",[1.]
        self.router.embed.side_effect = embed
        self.assertEqual(await self.router.remember(t,"answer"),"cancelled")
        self.assertFalse(self.store.available("visitor")["memory"])

    @unittest.skipUnless("peizong" in cap.AVATARS,"single avatar")
    async def test_peizong_revoke_before_generation(self):
        self.settings.value.update(dialogue_mode="fay_agent",avatar_id="peizong")
        self.s.p = SimpleNamespace(generation=1)
        turn = self.s.begin_turn('q')
        async def revoke(kind,**kwargs):
            if kind == "capability_result":
                self.identity = None
        self.s.emit = revoke
        http = Mock()
        with patch.object(fay,'_read_bailian_tts_config') as config:
            await fay.FayTurnRunner(http).run_turn(self.s,turn,"q")
            config.assert_not_called()
        self.assertFalse(self.s.playback_active)
        http.post.assert_not_called()

    async def test_probe_failure_is_not_empty_and_recovers(self):
        with patch.object(self.bridge.sdk.store,"probe",side_effect=RuntimeError):
            await self.s.refresh_lookups("xiaolin")
            self.assertNotIn(cap.EMPTY_KNOWLEDGE_RULE,self.s.current_instruction())
        await self.s.refresh_lookups("xiaolin")
        self.assertIn(cap.EMPTY_KNOWLEDGE_RULE,self.s.current_instruction())

    async def test_real_gateway_generation_drops_stale_audio(self):
        turn = self.s.begin_turn("question")
        self.s.p = Mock(generation=3)
        self.s.enqueue(dict(turn=turn,generation=2),b"\0"*640)
        self.s.enqueue(dict(turn=turn,generation=3,cancelled=True),b"\0"*640)
        self.s.p.enqueue_stream.assert_not_called()
        self.s.clear_local()
        self.s.p.flush_talk.assert_called_once()
        self.assertTrue(turn["cancelled"])

    async def test_role_filter(self):
        if "peizong" not in cap.AVATARS:
            with self.assertRaises(ValueError):
                self.router.store_for("peizong")
        else:
            self.store.put("knowledge","visitor","secret","a","test",[1.,0.])
            t = self.s.begin_turn("q")
            result = await self.router.search("knowledge","q","visitor",t,"peizong")
            self.assertEqual(result["matches"],[])
            self.router.embed.assert_not_awaited()

    async def test_permission_denial_and_shared_delete(self):
        identifier = self.store.put('knowledge',cap.DEFAULT_ADMIN_USER,'shared','data','test',[1.,0.])
        self.store.audit('another','private')
        self.identity = Principal('anon',GRANTS | {'shared_manage','audit_role'},kind='visitor')
        self.s.user = cap.DEFAULT_ADMIN_USER
        req = self.request('GET')
        req.headers['X-Xiaolin-User'] = 'local-admin'
        body = json.loads((await self.g.capabilities_api(req)).text)
        self.assertEqual(body['audit'],[])
        self.assertEqual(len(body['knowledge_documents']),1)
        with self.assertRaises(web.HTTPNotFound):
            await self.g.delete_knowledge(self.request('DELETE',identifier))
        with self.assertRaises(web.HTTPForbidden):
            await self.g.capabilities_api(self.request('POST',title='a',content='a'))
        turn = self.s.begin_turn('question')
        turn['completed'] = True
        self.assertEqual(await self.router.remember(turn,'answer'),'skipped')
        self.router.embed.assert_not_awaited()
        self.identity = Principal('admin',frozenset({'shared_manage','audit_role'}),kind='manager')
        self.assertTrue(json.loads((await self.g.delete_knowledge(self.request('DELETE',identifier))).text)['deleted'])
        self.assertEqual(len(json.loads((await self.g.capabilities_api(req)).text)['audit']),1)

    async def test_invalid_or_missing_identity(self):
        self.identity = None
        await self.s.refresh_lookups('xiaolin')
        self.assertEqual(self.s.lookups,{'knowledge':False,'memory':False})
        with self.assertRaises(web.HTTPForbidden):
            await self.g.capabilities_api(self.request('GET'))
        req = self.request('GET')
        req.query['avatar'] = 'unknown'
        with self.assertRaises(web.HTTPBadRequest):
            await self.g.capabilities_api(req)
        with self.assertRaises(ValueError):
            self.router.store_for('unknown')
        req = self.request('GET')
        req.headers.clear()
        with self.assertRaises(web.HTTPForbidden):
            await self.g.capabilities_api(req)
        self.router.embed.assert_not_awaited()

    async def test_stale_calls_and_revocation(self):
        self.store.put('knowledge','visitor','doc','text','test',[1.,0.])
        await self.s.refresh_lookups('xiaolin')
        for change in ('cancel','identity','role','new','disconnect'):
            self.s.closed = False
            self.settings.value['avatar_id'] = 'xiaolin'
            turn = self.s.begin_turn('question')
            async def embed(text):
                if change == 'cancel':
                    self.s.clear_local()
                if change == 'role':
                    self.settings.value['avatar_id'] = 'other'
                    self.settings.value['revision'] += 1
                if change == 'identity':
                    self.identity = Principal('other',GRANTS,version=2)
                if change == 'new':
                    self.s.begin_turn('new')
                if change == 'disconnect':
                    self.s.closed = True
                return ('test',[1.,0.])
            self.identity = Principal('visitor',GRANTS)
            self.router.embed.side_effect = embed
            provider = self.s.provider = AsyncMock()
            call = dict(task=asyncio.create_task(self.router.coordinate(turn,dict(
                knowledge_query='q',gesture='idle',attendance='skip'),lambda g:g)),call_id='x')
            await self.s.continue_tools(dict(turn=turn,calls=[call]),provider)
            provider.send.assert_not_awaited()
            self.router.post.assert_not_awaited()
            self.identity = Principal('visitor',GRANTS)
        self.assertEqual(self.router.embed.await_count,5)

    async def test_ordinary_snapshot_and_first_write(self):
        await self.s.refresh_lookups("xiaolin")
        self.s.provider = AsyncMock()
        self.s.refresh_instruction = gw.Session.refresh_instruction.__get__(self.s)
        with patch.object(self.bridge.sdk.store,'probe',side_effect=AssertionError), \
                patch.object(self.bridge.sdk.store,'list_visible',side_effect=AssertionError):
            for _ in range(50):
                await self.s.refresh_lookups("xiaolin")
                turn = self.s.begin_turn('hi')
                self.assertFalse(any(turn['lookups'].values()))
        self.router.embed.assert_not_awaited()
        self.router.post.assert_not_awaited()
        turn["completed"] = True
        self.s.begin_turn("next")
        await self.s.remember(turn,"answer")
        await self.s.remember(turn,"answer")
        self.assertTrue(self.s.lookups["memory"])
        self.assertEqual(self.store.generation,1)
        self.assertIn('memory_query',self.s.provider.send.await_args.kwargs['session']['instructions'])
        self.assertEqual([e['event'] for e in self.store.summary("visitor")['audit']],['memory_saved'])

    async def test_trace_fields_and_402_cooldown(self):
        self.store.put('knowledge','visitor','doc','text','test',[1.,0.])
        turn = self.s.begin_turn('private query')
        turn['trace'] = SimpleNamespace(data={})
        del self.router.embed
        config = dict(embedding_api_model="Pro/f",embedding_api_key="fake",embedding_base_url="mock",
                      rerank_api_model="Pro/r",rerank_api_key="fake",rerank_base_url="mock",
                      dashscope_api_key="fake",dashscope_embedding_model="test")
        self.store.put('knowledge','visitor','other','text','Pro/f',[1.,0.])
        embed = {'data':[{'embedding':[1.,0.]}]}
        ranking = {'output':{'results':[dict(index=0,relevance_score=.9)]}}
        self.router.post.side_effect = [RuntimeError('Provider HTTP 402'),embed,
                                       RuntimeError('Provider HTTP 402'),ranking,embed,ranking]
        with patch.object(cap,'credentials',return_value=config):
            for _ in range(2):
                result = await self.router.search('knowledge','private query','visitor',turn)
                self.assertEqual(result['matches'][0]['title'],'doc')
                self.assertIn('message', result)
        self.assertEqual(self.router.post.await_count,6)
        for key in ('sql_ms','embed_ms','rerank_ms','rank_ms','rows','comparable'):
            self.assertIn('knowledge_'+key,turn['trace'].data)
        self.assertNotIn('private',json.dumps(turn['trace'].data))

    async def test_actual_qwen_seed_tool_envelopes(self):
        self.store.put('knowledge','visitor','doc','text','test',[1.,0.])
        await self.s.refresh_lookups('xiaolin')
        for provider in [gw.QwenConnection(),gw.SeedConnection()]:
            self.s.provider = provider
            provider.ws = AsyncMock()
            turn = self.s.begin_turn('q')
            task = asyncio.create_task(self.router.coordinate(turn,
                dict(knowledge_query='q',attendance='skip',gesture='idle'),lambda g:g))
            await self.s.continue_tools(dict(turn=turn,calls=[dict(task=task,call_id='x')]),provider)
            messages = [json.loads(args.args[0]) for args in provider.ws.send.await_args_list]
            if isinstance(provider,gw.SeedConnection):
                self.assertEqual(len(messages),1)
                body = messages[0]['items'][0]['content'][0]['text']
            else:
                self.assertEqual([m['type'] for m in messages],['conversation.item.create','response.create'])
                body = messages[0]['item']['output']
            self.assertEqual(json.loads(body)['knowledge']['matches'][0]['content'],'text')

    async def test_small_fay_sse_no_local_retrieval_or_write(self):
        self.settings.value.update(dialogue_mode='fay_agent',gestures_enabled=False)
        self.s.p = SimpleNamespace(generation=1)
        turn = self.s.begin_turn('question')
        http = Mock()
        runner = fay.FayTurnRunner(http)
        runner.start = Mock()
        async def content():
            yield b'data: {"choices":[{"delta":{"content":"answer"}}]}'
            context=http.post.call_args.kwargs['json']['avatar_context']
            runner.inbox.accept(dict(CONV_ID='native', CONV_MSG_NO=0, IsEnd=True,
                                    EmptyTurn=True, Action=dict(context,conversation_id='native')))
            yield b'data: [DONE]'
        response = SimpleNamespace(status=200,content=content())
        http.post.return_value = AsyncMock()
        http.post.return_value.__aenter__.return_value = response
        with patch.object(fay,'ensure_fay_live',AsyncMock(return_value=True)), \
             patch.object(fay,'synthesize_fallback_pcm16k',AsyncMock(return_value=b'')), \
             patch.object(self.router,'search',AsyncMock()) as search:
            await runner.run_turn(self.s,turn,'question')
            search.assert_not_awaited()
        self.assertEqual(turn['answer'],'answer')
        self.assertEqual(http.post.call_count,1)
        self.assertEqual(await self.router.remember(turn,'answer'),'skipped')
        self.router.embed.assert_not_awaited()

    @unittest.skipUnless("peizong" in cap.AVATARS,"single avatar")
    async def test_peizong_has_own_knowledge_and_generation(self):
        self.settings.value.update(dialogue_mode='fay_agent',avatar_id='peizong',gestures_enabled=False)
        self.s.p = SimpleNamespace(generation=1)
        self.g.peizong_persona = {}
        self.store.put('knowledge','visitor','x','secret-x','test',[1.,0.])
        self.router.store_for('peizong').put('knowledge','visitor','p','only-p','test',[1.,0.])
        turn = self.s.begin_turn('q')
        http = Mock()
        response = AsyncMock(status=200)
        response.json.return_value = {'choices':[{'message':{'content':'answer'}}]}
        http.post.return_value = AsyncMock()
        http.post.return_value.__aenter__.return_value = response
        with patch.object(fay,'_read_bailian_tts_config',return_value={'api_key':'mock'}), \
             patch.object(fay,'synthesize_fallback_pcm16k',AsyncMock(return_value=b'')):
            await fay.FayTurnRunner(http).run_turn(self.s,turn,'q')
        self.assertEqual(http.post.call_count,1)
        self.assertIn("only-p",str(http.post.call_args.kwargs['json']))
        self.assertNotIn("secret-x",str(http.post.call_args.kwargs['json']))
        self.assertEqual(await self.router.remember(turn,'answer'),'saved')
        self.assertFalse(self.store.available('visitor')['memory'])

    async def test_reopen_legacy_after_write_and_delete(self):
        ids = await self.router.add_knowledge('ignored','doc','a'*701,'xiaolin',session=self.s)
        await self.g.delete_knowledge(self.request('DELETE',ids[0]))
        t = self.s.begin_turn('question')
        t['completed'] = True
        await self.router.remember(t,'answer')
        await self.bridge.sdk.close()
        old = cap.Router(self.settings,None)
        self.assertIsNone(old.knowledge_bridge)
        self.assertEqual([row['id'] for row in old.store.rows("knowledge","visitor")],ids[1:])
        self.assertEqual([row['turn_id'] for row in old.store.rows("memory","visitor")],[t['id']])
        self.assertEqual(old.store.available('visitor'),dict(knowledge=True,memory=True))
