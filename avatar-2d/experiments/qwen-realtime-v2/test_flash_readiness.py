import asyncio
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import provider
import realtime_models
import probe_flash_readiness as ready


CREATED = {'type': 'session.created'}
IDENTITY = {'model': ready.FLASH, 'voice': 'only-fixture'}
UPDATED = {'type': 'session.updated', 'session': IDENTITY}
DENIED = {'code': 'Arrearage', 'message': 'never-show-this'}


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = []
        self.reached = asyncio.Event()
        self.ws = NS(send=AsyncMock(), response_headers={}, closed=False, transport=Mock())
        self.ws.recv = AsyncMock(side_effect=self.read)
        self.ws.close = AsyncMock(side_effect=self.close)
        self.connect = AsyncMock(return_value=self.ws)
        for change in (patch.object(provider, 'api_key', return_value='never-show-this'),
                       patch.object(provider, 'ws_connect', self.connect),
                       patch.object(realtime_models, 'voice_for', return_value='only-fixture'),
                       patch.object(ready, 'GRACE', .018),
                       patch.object(ready, 'DEADLINE', .3),
                       patch.object(ready, 'CLOSE', .04)):
            change.start()
            self.addCleanup(change.stop)

    async def read(self):
        if self.events:
            item = self.events.pop(0)
            if isinstance(item, Exception):
                raise item
            return json.dumps(item)
        self.reached.set()
        await asyncio.Future()

    async def close(self):
        self.ws.closed = True

    async def run_probe(self, *events):
        self.events[:] = events
        info = await ready.verify('probe-fixture')
        self.assertEqual(set(info), {'created_ms', 'updated_ms', 'elapsed_ms',
                                    'phase', 'reason', 'ready', 'released'})
        self.assertNotIn('never-show-this', json.dumps(info))
        self.assertNotIn('only-fixture', json.dumps(info))
        self.connect.assert_awaited_once()
        self.ws.close.assert_awaited_once()
        for call in self.ws.send.await_args_list:
            req = json.loads(call.args[0])
            self.assertEqual(req['type'], 'session.update')
            self.assertEqual(req['session']['tools'], [])
        self.assertLessEqual(self.ws.send.await_count, 1)
        return info

    async def test_clean(self):
        r = await self.run_probe(CREATED, UPDATED)
        self.assertTrue(r['ready'] and r['released'])
        self.assertEqual(r['phase'], 'verified')
        self.assertLessEqual(r['created_ms'], r['updated_ms'])
        self.ws.send.assert_awaited_once()

    async def test_early(self):
        r = await self.run_probe(DENIED)
        self.assertEqual((r['reason'], r['phase']), ('account', 'open'))
        self.ws.send.assert_not_awaited()

    async def test_mid_config(self):
        r = await self.run_probe(CREATED, DENIED)
        self.assertEqual((r['reason'], r['phase']), ('account', 'update'))
        self.assertIsNone(r['updated_ms'])

    async def test_after_updated(self):
        r = await self.run_probe(CREATED, UPDATED, dict(type='error', error=DENIED))
        self.assertEqual((r['reason'], r['phase']), ('account', 'settle'))
        self.assertIsNotNone(r['updated_ms'])

    async def test_uncertain_voice(self):
        r = await self.run_probe(CREATED, dict(UPDATED, session={'model': ready.FLASH}))
        self.assertEqual(r['reason'], 'identity')

    async def test_different_provider(self):
        r = await self.run_probe(CREATED, dict(UPDATED, session=dict(IDENTITY, model='wrong')))
        self.assertEqual(r['reason'], 'identity')

    async def test_changed_identity(self):
        r = await self.run_probe(CREATED, UPDATED, dict(UPDATED, session=dict(IDENTITY, voice='other')))
        self.assertEqual((r['reason'], r['phase']), ('identity', 'settle'))

    async def test_turn_is_not_allowed(self):
        r = await self.run_probe(CREATED, UPDATED, {'type':'response.created'})
        self.assertEqual(r['reason'], 'provider')

    async def test_receive_timeout_is_not_silence(self):
        r = await self.run_probe(CREATED, UPDATED, TimeoutError('never-show-this'))
        self.assertEqual((r['reason'], r['phase']), ('timeout', 'settle'))

    async def test_no_updated_and_close_blocks(self):
        self.ws.close.side_effect = self.read
        with patch.object(ready, 'DEADLINE', .08):
            r = await asyncio.wait_for(self.run_probe(CREATED), 1)
        self.assertEqual((r['reason'], r['phase']), ('timeout', 'update'))
        self.assertFalse(r['released'])
        self.ws.transport.abort.assert_called_once()

    async def test_unconfirmed_close(self):
        self.ws.close.side_effect = None
        r = await self.run_probe(CREATED, UPDATED)
        self.assertFalse(r['ready'] or r['released'])
        self.assertEqual(r['reason'], 'cleanup')

    async def test_cleanup_fault_does_not_hide_denial(self):
        self.ws.close.side_effect = OSError('never-show-this')
        r = await self.run_probe(CREATED, DENIED)
        self.assertEqual((r['reason'], r['released']), ('account', False))
        self.ws.transport.abort.assert_called_once()

    async def test_cancel_no_late_reader(self):
        self.events[:] = [CREATED, UPDATED]
        with patch.object(ready, 'GRACE', 1):
            task = asyncio.create_task(ready.verify('fixture'))
            await asyncio.wait_for(self.reached.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(self.ws.closed)
        self.ws.close.assert_awaited_once()

    async def test_forbid_second_send_and_other_messages(self):
        peer = ready.ReadinessPeer(NS(model=ready.FLASH, voice='only-fixture'))
        peer.ws = self.ws
        with self.assertRaises(provider.ProviderError):
            await peer.send('input_audio_buffer.append')
        await peer.send('session.update', session={'tools':[]})
        with self.assertRaises(provider.ProviderError):
            await peer.send('session.update', session={'tools':[]})
        self.ws.send.assert_awaited_once()

    async def test_never_select_another_default(self):
        with patch.object(ready, 'MODEL', 'other'):
            r = await ready.verify('fixture')
        self.assertFalse(r['ready'])
        self.connect.assert_not_awaited()
