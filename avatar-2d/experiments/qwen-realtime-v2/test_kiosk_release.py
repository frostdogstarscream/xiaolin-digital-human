"""P0 regression checks with no external services."""
import asyncio
import tempfile
import unittest
from collections import deque
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
import gateway50
import capabilities
import kiosk_policy as kiosk
import seeduplex
import turn_manager


class Isolation(unittest.IsolatedAsyncioTestCase):
    def test_voice_identity_is_scoped_to_real_kiosk(self):
        with tempfile.TemporaryDirectory() as tmp:
            gateway=NS(settings=capabilities.Settings(Path(tmp)),mcp_catalog=[],active_persona_prompt=lambda aid:'小霖')
            session=gateway50.Session(gateway,None,'visitor')
            with patch.object(kiosk,'ENABLED',True):
                prompt=session.current_instruction()
                self.assertIn('听到了，请讲',prompt)
                self.assertIn('不声称能看到访客',prompt)
                session.validation=True
                self.assertNotIn('听到了，请讲',session.current_instruction())
            with patch.object(kiosk,'ENABLED',False):
                session.validation=False
                self.assertNotIn('听到了，请讲',session.current_instruction())

    async def test_late_stop_and_transcription(self):
        new = dict(id="new", source="voice", text="")
        old = dict(id="old", source="voice", cancelled=True)
        events = [dict(type="input_audio_buffer.speech_stopped", item_id=i) for i in ("old","missing",None)]
        events += [dict(type="conversation.item.input_audio_transcription.completed", item_id=i, transcript=text)
                   for i,text in [("old","停一下"),("missing","停一下"),("new","正常"),("new","停一下")]]
        session = NS(closed=False, connection_token=object(), provider=NS(receive=AsyncMock(side_effect=events+[asyncio.CancelledError()])),
                     dlog=Mock(), user_speaking=True, current_wake_spec=lambda:"小霖小霖",
                     turn=new, inputs={"old":old,"new":new}, validation=False,
                     interrupt=AsyncMock(), emit=AsyncMock(), start_trace=Mock())
        await gateway50.Session.receive_provider(session)
        self.assertTrue(session.user_speaking)
        self.assertNotIn("speech_stop_at",new)
        session.interrupt.assert_not_called()
        session.emit.assert_awaited_once()
        session.dlog.update_turn.assert_any_call("old",user_text="停一下")
        self.assertEqual(new["text"],"正常")

    async def test_duplicate_and_reconnected_input(self):
        s = NS(turn=dict(source="voice"), inputs={})
        turn_manager.register(s.inputs,"a",s.turn)
        self.assertIs(turn_manager.accept(s,dict(item_id="a"),"stop"),s.turn)
        s.turn["speech_stop_at"] = 1
        self.assertIsNone(turn_manager.accept(s,dict(item_id="a"),"stop"))
        s.inputs.clear()
        self.assertIsNone(turn_manager.accept(s,dict(item_id="a"),"asr"))

    async def test_seed_late_completion(self):
        conn = NS(item=None,pending=deque())
        for kind,item in [("started","old"),("started","new"),("completed","old"),
                          ("completed","new"),("completed","new")]:
            seeduplex.SeedConnection.convert(conn,dict(type=seeduplex.ASR+kind,item_id=item,transcript="停一下"))
        self.assertEqual([e["item_id"] for e in conn.pending if e["type"].endswith("speech_stopped")],["new"])

    async def test_public_display_cannot_manage(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(kiosk,"ENABLED",True), \
                patch.object(kiosk,"ADMIN",Path(tmp)/"auth"):
            kiosk.ADMIN.write_text("a"*64)
            handler=AsyncMock(return_value=web.Response())
            for path in ("/api/logs","/api/settings","/api/knowledge","/api/admin/release","/api/logs/export"):
                req=NS(path=path,headers={"X-Demo-Session":"display"})
                with self.assertRaises(web.HTTPForbidden):
                    await kiosk.gate(req,handler)
                req.headers={"X-Xiaolin-Admin":"a"*64}
                self.assertEqual((await kiosk.gate(req,handler)).status,200)
            with self.assertRaises(web.HTTPForbidden):
                await kiosk.gate(NS(path="/api/fay/sync",headers=req.headers),handler)
            for data in ({"memory_enabled":True},{"dialogue_mode":"fay_agent"},{"model":"invalid"}):
                with self.assertRaises(web.HTTPBadRequest):
                    kiosk.validate_settings(data)

    async def test_close_while_sending(self):
        ws=NS(closed=False,send_json=AsyncMock(side_effect=ConnectionResetError()))
        await gateway50.Session.emit(NS(closed=False,ws=ws),"provider_stopped")
        ws.send_json.assert_awaited_once()

    async def test_coordinator_uses_only_m31(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(kiosk,"ENABLED",True):
            settings=capabilities.Settings(Path(temp))
            settings.value.update(avatar_id="xiaolin",memory_enabled=False,mcp_enabled=False,
                                  coordinator_enabled=True,knowledge_enabled=True)
            router=capabilities.Router(settings,None)
            router._legacy_search=AsyncMock(side_effect=AssertionError())
            router.m31.request=AsyncMock(side_effect=[dict(count=0),dict(count=1),
                dict(status="ok",matches=[dict(title="示例",content="导览台在五楼")])])
            s=gateway50.Session(NS(settings=settings,router=router,dlog=Mock(),mcp_catalog=[]),
                                NS(closed=False),"random-visitor")
            await s.refresh_lookups("xiaolin")
            self.assertFalse(s.available_lookups("xiaolin")["knowledge"])
            await s.refresh_lookups("xiaolin")
            schema=s.active_tools()[0]["function"]["parameters"]
            self.assertIn("knowledge_query",schema["required"])
            self.assertNotIn("memory_query",schema["properties"])
            self.assertNotIn("web_query",schema["properties"])
            s.begin_turn("导览台在哪",source="text")
            result=await router.coordinate(s.turn,dict(attendance="skip",gesture="idle",
                knowledge_query="导览台"),lambda g:g)
            self.assertEqual(result["knowledge"]["matches"][0]["content"],"导览台在五楼")
            router.m31.request.assert_awaited_with("search",query="导览台")
            router._legacy_search.assert_not_called()
            self.assertEqual(await router.remember(s.turn,"测试"),"skipped")

    async def test_prefetch_is_turn_local_and_never_substitutes_another_query(self):
        m=kiosk.M31()
        router=NS(allowed=Mock(return_value=True))
        turn=dict(avatar_id='xiaolin',source='voice',lookups=dict(knowledge=True),trace=Mock(data={}))
        def start():
            m.prefetch(router,turn,'请问热线项目提升多少？')
            return turn['_m31_pending'][-1]
        m.request=AsyncMock(return_value=dict(status='ok',matches=['原文']))
        m.prefetch(router,turn,'一加一等于几？')
        self.assertNotIn('_m31_pending',turn)
        await start()
        hit=await m.search(router,turn,'热线项目提升多少')
        self.assertEqual(hit['matches'],['原文'])
        self.assertEqual(m.request.await_count,1)
        self.assertNotIn('_m31_pending',turn)
        self.assertEqual((await m.search(router,turn,'原句'))['status'],'unavailable')
        turn['text']='请问热线项目提升多少？'
        await start()
        self.assertEqual((await m.search(router,turn,'原句'))['matches'],['原文'])
        self.assertEqual(m.request.await_count,2)
        await start()
        await m.search(router,turn,'热线项目覆盖哪里')
        m.request.assert_awaited_with('search',query='热线项目覆盖哪里')
        await start()
        m.generation+=1
        await m.search(router,turn,'热线项目提升多少')
        m.request.assert_awaited_with('search',query='热线项目提升多少')
        await start()
        router.allowed.return_value=False
        self.assertEqual((await m.search(router,turn,'热线项目提升多少'))['matches'],[])
        self.assertNotIn('_m31_pending',turn)
        router.allowed.return_value=True
        task=start()
        m.discard(turn)
        await asyncio.gather(task,return_exceptions=True)
        self.assertTrue(task.cancelled())

    async def test_tool_before_asr_waits_for_same_turn_or_cancellation(self):
        m=kiosk.M31()
        router=NS(allowed=Mock(return_value=True))
        m.request=AsyncMock(return_value=dict(status='ok',matches=['本轮']))
        for cancelled in (True,False):
            turn=dict(avatar_id='xiaolin',source='voice')
            task=asyncio.create_task(m.search(router,turn,'原句'))
            await asyncio.sleep(0)
            if cancelled:
                turn['cancelled']=True
                router.allowed.return_value=False
                m.discard(turn)
                self.assertEqual((await task)['status'],'stale')
                m.request.assert_not_called()
                router.allowed.return_value=True
            else:
                turn['text']='热线项目'
                turn['_m31_transcript'].set()
                self.assertEqual((await task)['matches'],['本轮'])
                m.request.assert_awaited_once_with('search',query='热线项目')
            self.assertNotIn('_m31_transcript',turn)

    async def test_m31_fail_closed(self):
        m=kiosk.M31()
        router=NS(allowed=Mock(return_value=True))
        m.request=AsyncMock(side_effect=web.HTTPServiceUnavailable())
        self.assertEqual((await m.search(router,dict(avatar_id="peizong"),"测试"))["status"],"disabled")
        m.request.assert_not_called()
        self.assertEqual((await m.search(router,dict(avatar_id="xiaolin"),"测试"))["status"],"unavailable")
        m.request=AsyncMock(return_value=dict(status="ok",matches=["已撤销"]))
        router.allowed.side_effect=[True,False]
        result=await m.search(router,dict(avatar_id="xiaolin"),"测试")
        self.assertEqual(result,dict(status="stale",matches=[]))
