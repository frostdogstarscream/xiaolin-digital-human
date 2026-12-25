"""Exercise delayed control requests with no network, model, GPU, or real data."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web

import gateway50 as gw


def owner():
    return NS(id='display', closed=False, user='guest', direct_tools_ok=False, provider=True,
              user_speaking=False, playback_active=False, validation=False,
              refresh_instruction=AsyncMock(), refresh_lookups=AsyncMock(), emit=AsyncMock())


class ControlOwnerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root=TemporaryDirectory()
        self.addCleanup(root.cleanup)
        g=self.g=gw.Gateway.__new__(gw.Gateway)
        g.owner=self.previous=owner()
        g.settings_lock=asyncio.Lock()
        g.settings=Mock()
        g.settings.value=dict(avatar_id='amber', revision=7, wake_word='Hi', model='fixture',
                              dialogue_mode='qwen_realtime', lipsync_backend='renderer1',
                              vad_threshold=0.5, vad_silence_ms=400)
        g.settings.public=lambda: dict(g.settings.value)
        g.settings.validate=lambda data: {**g.settings.value, **data}
        g.router=NS(add_knowledge=AsyncMock(return_value=['id']), store_for=Mock(),
                    knowledge_bridge=None, m31=NS(request=AsyncMock(return_value={'ok':True}),
                                                  instructions=''))
        g.assets=NS()
        g.renderer=Mock()
        g.render_loader=NS(prepare=AsyncMock())
        g.configure_video=Mock()
        g.wake_map_path=Path(root.name)/'wake.json'
        g.avatar_wake_words={'amber':'Hi','blue':'Hello'}
        g.wake_map_path.write_text(json.dumps(g.avatar_wake_words), encoding='utf8')
        g.refresh_fay_state=AsyncMock(return_value=dict(avatar_id='amber'))
        for p in (patch.object(gw.kiosk,'ENABLED',False), patch.object(gw.kiosk,'PEIZONG',False),
                  patch.object(gw,'AVATARS',('amber','blue')),
                  patch.object(gw,'avatar_profile',return_value={'default_wake_word':'Hi'})):
            p.start()
            self.addCleanup(p.stop)

    def request(self, method='POST', data=None, *, change=None):
        async def body():
            if change:change()
            return data or dict(title='label',content='fixture')
        return NS(method=method, json=body, query={}, match_info={'identifier':'item'}, headers={
            'X-Demo-Session':'display', 'X-Demo-Avatar':'amber', 'X-Demo-Revision':'7'})

    def replace(self):
        # A second owner may have the same external identifier.
        self.g.owner=owner()

    async def test_stale_revision_rejected_before_read(self):
        self.g.settings.value['revision']=9
        for fn in (self.g.settings_api,self.g.capabilities_api,self.g.logs_api,
                   self.g.fay_sync_api,self.g.switch_avatar_api):
            with self.subTest(fn=fn.__name__),self.assertRaises(web.HTTPConflict):
                await fn(self.request('GET', data={'avatar_id':'blue'}))
        self.g.router.store_for.assert_not_called()
        self.g.refresh_fay_state.assert_not_awaited()

    async def test_old_session_cannot_supply_current_view(self):
        req=self.request()
        req.headers['X-Demo-Session']='other'
        with self.assertRaises(web.HTTPForbidden):
            await self.g.settings_api(req)

    async def test_role_query_is_not_a_selector(self):
        request=self.request()
        request.query['avatar']='blue'
        with self.assertRaises(web.HTTPConflict):
            await self.g.delete_knowledge(request)
        self.g.router.store_for.assert_not_called()

    async def test_delayed_knowledge_body_stops_before_write(self):
        with self.assertRaises(web.HTTPConflict):
            await self.g.capabilities_api(self.request(change=self.replace))
        self.g.router.add_knowledge.assert_not_awaited()

    async def test_save_already_submitted_has_no_followup_on_new_owner(self):
        async def write(*a, **kw):
            self.replace()
            return ['id']
        self.g.router.add_knowledge.side_effect=write
        with self.assertRaises(web.HTTPConflict):
            await self.g.capabilities_api(self.request())
        self.g.router.add_knowledge.assert_awaited_once()
        self.previous.refresh_instruction.assert_not_awaited()
        self.g.owner.refresh_instruction.assert_not_awaited()

    async def test_authorized_submission_unchanged(self):
        value=json.loads((await self.g.capabilities_api(self.request())).text)
        self.assertEqual(value, {'ids':['id'],'avatar_id':'amber'})
        self.previous.refresh_instruction.assert_awaited_once()
        self.g.router.add_knowledge.assert_awaited_once_with(
            'guest','label','fixture',avatar_id='amber',session=self.previous)

    async def test_fay_result_does_not_replace_new_owner(self):
        async def refresh(**kwargs):
            self.replace()
            return dict(avatar_id='amber')
        self.g.refresh_fay_state.side_effect=refresh
        with self.assertRaises(web.HTTPConflict):
            await self.g.fay_sync_api(self.request())
        self.assertFalse(self.g.owner.direct_tools_ok)
        self.g.owner.emit.assert_not_awaited()

    async def test_detached_fay_update_cannot_emit_to_new_socket(self):
        self.previous.refresh_instruction.side_effect=self.replace
        with self.assertRaises(web.HTTPConflict):
            await self.g.fay_sync_api(self.request())
        self.g.owner.emit.assert_not_awaited()
        self.previous.emit.assert_not_awaited()

    async def test_standalone_admin_compatibility(self):
        req=self.request('GET')
        req.headers={}
        self.assertEqual(json.loads((await self.g.settings_api(req)).text),self.g.settings.value)
        req.method='POST'
        await self.g.fay_sync_api(req)
        self.previous.emit.assert_awaited_once()

    async def test_replacing_owner_during_kiosk_write(self):
        async def save(*args,**kwargs):
            self.replace()
            return {'ok':True}
        self.g.router.m31.request.side_effect=save
        with patch.object(gw.kiosk,'ENABLED',True):
            with self.assertRaises(web.HTTPConflict):
                await self.g.capabilities_api(self.request())
            self.g.router.m31.request.assert_not_awaited()
            # Kiosk alias, still using the same in-memory fixture and mock API.
            self.g.settings.value['avatar_id']='xiaolin'
            req=self.request()
            req.headers['X-Demo-Avatar']='xiaolin'
            with self.assertRaises(web.HTTPConflict):
                await self.g.capabilities_api(req)
        self.g.router.m31.request.assert_awaited_once()
        self.g.owner.refresh_lookups.assert_not_awaited()

    async def test_control_lock_revalidates_queued_request(self):
        entered=asyncio.Event()
        req=self.request(data=dict(wake_word='Other'),change=entered.set)
        async with self.g.settings_lock:
            work=asyncio.create_task(self.g.settings_api(req))
            await asyncio.wait_for(entered.wait(),2)
            self.g.settings.value['revision']+=2
        with self.assertRaises(web.HTTPConflict):
            await work
        self.g.settings.update.assert_not_called()

    async def test_prepared_renderer_retires_without_writing_wake_map(self):
        ready=Mock()
        async def load(*args):
            self.replace()
            return ready
        self.g.render_loader.prepare.side_effect=load
        before=self.g.wake_map_path.read_bytes()
        with self.assertRaises(web.HTTPConflict):
            await self.g.settings_api(self.request(data=dict(lipsync_backend='renderer2',wake_word='Late')))
        ready.retire.assert_called_once()
        self.g.renderer.retire.assert_not_called()
        self.g.settings.update.assert_not_called()
        self.g.configure_video.assert_not_called()
        self.assertEqual(self.g.avatar_wake_words['amber'],'Hi')
        self.assertEqual(self.g.wake_map_path.read_bytes(),before)

    async def test_settings_failure_restores_previous_wake_values(self):
        self.g.settings.update.side_effect=OSError('simulated write failure')
        with self.assertRaises(OSError):
            await self.g.settings_api(self.request(data=dict(wake_word='Failed')))
        self.assertEqual(json.loads(self.g.wake_map_path.read_bytes()),{'amber':'Hi','blue':'Hello'})
        self.assertEqual(self.g.avatar_wake_words['amber'],'Hi')

    async def test_model_probe_does_not_commit_for_successor(self):
        self.g._require_peizong_standby=Mock()
        candidate=Mock(voice='synthetic')
        candidate.create.return_value=NS(close=AsyncMock())
        candidate.connect=AsyncMock(side_effect=lambda *a, **kwargs:self.replace())
        with patch.object(gw.kiosk,'PEIZONG',True), patch.object(gw.kiosk,'validate_settings'), \
             patch.object(gw.kiosk,'check_profile'), patch.object(gw,'ModelBinding',return_value=candidate), \
             patch('peizong_search.instructions',return_value=''),patch('peizong_search.mode',return_value='off'):
            with self.assertRaises(web.HTTPConflict):
                await self.g.settings_api(self.request(data=dict(model='mock-two')))
        candidate.create.return_value.close.assert_awaited_once()
        self.g.settings.update.assert_not_called()


if __name__ == '__main__':
    unittest.main()
