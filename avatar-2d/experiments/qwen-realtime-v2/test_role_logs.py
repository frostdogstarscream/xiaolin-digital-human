"""Isolated dialogue persistence. Synthetic roles and a temporary local database."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web

import gateway50 as gw
from capabilities import Router
from log_writer import DialogueWriter, RoleDialogueWriters, role_writer, turn_writer


class ScopedLogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name)
        self.logs = RoleDialogueWriters(self.path, ('amber', 'blue'))
        self.addAsyncCleanup(self.logs.close)
        self.a, self.b = (self.logs.for_role(r) for r in ('amber', 'blue'))
        self.gateway = gw.Gateway.__new__(gw.Gateway)
        self.gateway.dlog = self.logs
        self.gateway.owner = SimpleNamespace(id='same')
        self.gateway.settings = SimpleNamespace(value=dict(avatar_id='amber'))
        kiosk = patch.object(gw.kiosk, 'ENABLED', False)
        kiosk.start()
        self.addCleanup(kiosk.stop)

    def request(self, method='GET', role='amber', **query):
        return SimpleNamespace(method=method, query=query, headers={
            'X-Demo-Session': 'same', 'X-Demo-Avatar': role,
        })

    async def populate(self):
        for role in ('amber', 'blue'):
            turn = dict(id='same-turn', avatar_id=role)
            writer = turn_writer(self.logs, turn)
            writer.start_turn(turn['id'], session_id='same', user_text='question-'+role, avatar_id=role)
            writer.log_event('sample', 'event-'+role, session_id='same', level='warn')
            writer.update_turn(turn['id'], status='completed', assistant_text='reply-'+role)
        await asyncio.gather(self.a.admin('query'), self.b.admin('query'))

    async def test_query_and_export_use_server_role(self):
        await self.populate()
        for role, other in [('amber','blue'), ('blue','amber')]:
            self.gateway.settings.value['avatar_id'] = role
            req = self.request(role=role)
            response = await self.gateway.logs_api(req)
            self.assertEqual(len(json.loads(response.text)['entries']), 2)
            exported = await self.gateway.logs_export_api(req)
            for content in (response.text, exported.text):
                self.assertNotIn(other, content)
                for label in ('question-', 'reply-', 'event-'):
                    self.assertIn(label+role, content)

    async def test_delete_removes_only_one_database_and_its_daily_files(self):
        await self.populate()
        def daily(writer):
            return {p.name: p.read_bytes() for p in writer.store.log_dir.glob('*.jsonl')}
        before = daily(self.b)
        self.assertTrue(before and daily(self.a))
        self.assertNotEqual(self.a.store.db_path, self.b.store.db_path)
        self.assertTrue(json.loads((await self.gateway.logs_api(self.request('DELETE'))).text)['cleared'])
        self.assertEqual(daily(self.a), {})
        self.assertEqual(before, daily(self.b))
        self.assertEqual(len((await self.a.admin('query'))['entries']), 0)
        self.assertEqual(len((await self.b.admin('query'))['entries']), 2)

    async def test_pending_clear_cannot_follow_a_role_switch(self):
        await self.populate()
        started = asyncio.Event()
        proceed = asyncio.Event()
        actual = self.a.admin

        async def pause(*args, **kwargs):
            started.set()
            await proceed.wait()
            return await actual(*args, **kwargs)

        with patch.object(self.a, 'admin', pause):
            task = asyncio.create_task(self.gateway.logs_api(self.request('DELETE')))
            await asyncio.wait_for(started.wait(), 2)
            self.gateway.settings.value['avatar_id'] = 'blue'
            proceed.set()
            await task
        self.assertEqual((await self.a.admin('query'))['entries'], [])
        self.assertEqual(len((await self.b.admin('query'))['entries']), 2)

    async def test_stale_claim_cannot_read_export_or_clear(self):
        await self.populate()
        for req in (self.request(role='blue'), self.request(avatar='blue')):
            for handler in (self.gateway.logs_api, self.gateway.logs_export_api):
                with self.assertRaises(web.HTTPConflict):
                    await handler(req)
            req.method='DELETE'
            with self.assertRaises(web.HTTPConflict):
                await self.gateway.logs_api(req)
        for w in (self.a, self.b):
            self.assertEqual(len((await w.admin('query'))['entries']), 2)

    async def test_original_authorization_is_still_required(self):
        req=self.request()
        req.headers['X-Demo-Session']='stale'
        with self.assertRaises(web.HTTPForbidden):
            await self.gateway.logs_export_api(req)

    async def test_legacy_and_validation_data_stay_separate(self):
        for path in (self.path, self.path/'validation'):
            private = DialogueWriter(path)
            self.addAsyncCleanup(private.close)
            self.assertIs(turn_writer(private, {}), private)
            self.assertIs(role_writer(private, 'amber'), private)
            private.start_turn('old', user_text='prior')
            self.assertIn('prior', await private.admin('export_jsonl'))
            await self.a.admin('clear')
            self.assertIn('prior', await private.admin('export_jsonl'))
        self.assertEqual(await self.b.admin('export_jsonl'), '')
        self.assertEqual(await self.a.admin('export_jsonl'), '')

    async def test_invalid_role_cannot_fall_back(self):
        for role in (None, '', 'absent', '../blue', 'AMBER', 2):
            with self.assertRaises(ValueError):
                turn_writer(self.logs, dict(avatar_id=role))
        for roles in ((), ('../amber',), ('blue', 'blue'), ('a/b',), 'blue', ('a\\b',), ('BLUE',)):
            with self.assertRaises(ValueError):
                RoleDialogueWriters(self.path, roles)
        self.assertFalse((self.path / 'dialogue_logs.sqlite3').exists())

    async def test_restored_database_alias_fails_before_use(self):
        other = self.path / 'role-logs/role-third'
        other.mkdir()
        (other / 'dialogue_logs.sqlite3').hardlink_to(self.a.store.db_path)
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            RoleDialogueWriters(self.path, ('amber', 'third'))

    async def test_late_warning_and_error_do_not_enter_current_session(self):
        turn = dict(id='same-turn', avatar_id='blue')
        router = Router.__new__(Router)
        router.dlog = self.logs
        router.settings = self.gateway.settings
        router._warn_log('warn', 'blue-warning', turn=turn)
        router._warn_log('warn', 'fixture-warning', turn=dict(turn, validation_only=True))
        session = gw.Session.__new__(gw.Session)
        session.gateway = self.gateway
        session.turn = dict(turn, avatar_id='amber')
        session.id = 'same'
        session.dlog = self.logs
        session.emit = AsyncMock()
        await session.report_error('test', 'blue-error', turn_id=turn['id'], origin_turn=turn)
        session.emit.assert_not_awaited()
        self.assertEqual(await self.a.admin('export_jsonl'), '')
        blue = await self.b.admin('export_jsonl')
        self.assertIn('blue-warning', blue)
        self.assertIn('blue-error', blue)
        self.assertNotIn('fixture-warning', blue)

    async def test_shutdown_drains_every_queue_and_preserves_metrics(self):
        self.a.start_turn('a')
        self.b.start_turn('b')
        self.assertEqual(self.logs.metrics()['pending'], 2)
        await self.logs.close()
        self.assertEqual(self.logs.metrics()['pending'], 0)
        self.assertEqual(self.logs.metrics()['completed'], 2)
        self.assertFalse(self.a.start_turn('later'))
        self.assertEqual(self.logs.metrics()['rejected'], 1)

    async def test_reopening_preserves_both_roles(self):
        await self.populate()
        await self.logs.close()
        again = RoleDialogueWriters(self.path, ('blue', 'amber'))
        self.addAsyncCleanup(again.close)
        for role, other in [('blue', 'amber'), ('amber', 'blue')]:
            data = await again.for_role(role).admin('export_jsonl')
            self.assertIn('reply-'+role, data)
            self.assertNotIn('reply-'+other, data)


if __name__ == '__main__':
    unittest.main()
