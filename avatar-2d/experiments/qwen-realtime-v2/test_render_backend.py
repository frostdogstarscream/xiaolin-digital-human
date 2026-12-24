import asyncio
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch
import threading

from render_backend import RenderRuntime, RenderLoader


class Presenter:
    def __init__(self, opt, assets, callback):
        self.assets = assets


def engine():
    assets = NS(close=Mock(), bundle=lambda aid: NS(avatar_id='studio'))
    return NS(BACKEND_ID='dit-v2', Assets=Mock(return_value=assets), Presenter=Presenter,
              options=lambda session, avatar_id: NS(avatar_id=avatar_id, session=session))


class TestRenderRuntime(IsolatedAsyncioTestCase):
    def test_retire_does_not_release_a_live_generation(self):
        module = engine()
        hold = module.Assets.return_value
        runtime = RenderRuntime.load('wav2lip', 'studio', importer=lambda _: module)
        opt = runtime.options('s', 'studio')
        p, first = runtime.presenter(opt, None, 'studio')
        q, last = runtime.presenter(opt, None, 'studio')
        self.assertIs(p.assets, q.assets)
        self.assertEqual(runtime.summary()['backend'], 'dit-v2')
        self.assertEqual(runtime.fps, 50)
        runtime.retire()
        first()
        first()
        self.assertEqual(runtime.sessions, 1)
        hold.close.assert_not_called()
        with self.assertRaises(RuntimeError):
            runtime.options('new', 'studio')
        last()
        runtime.retire()
        hold.close.assert_called_once()
        self.assertIsNone(runtime.assets)
        module.Assets.assert_called_once()

    def test_cannot_misroute_a_session_or_silently_fallback(self):
        module = engine()
        runtime = RenderRuntime.load('dit-v2', 'studio', importer=lambda _: module)
        with self.assertRaises(ValueError):
            runtime.options('x', 'unavailable')
        with self.assertRaises(ValueError):
            runtime.presenter(NS(avatar_id='wrong'), None, 'studio')
        self.assertEqual(runtime.sessions, 0)
        with self.assertRaises(ValueError):
            RenderRuntime.load('other', 'studio', importer=lambda _: module)
        with self.assertRaises(ValueError):
            RenderRuntime.load('dit-v2', 'wrong', importer=lambda _: module)
        module.Assets.return_value.close.assert_called_once()

    def test_optional_legacy_backends_keep_native_frame_rate(self):
        for selector, expected, rate in [('musetalk','musetalk_engine',25), ('wav2lip','engine50',50)]:
            module = NS(Assets=lambda:NS(avatar_id='legacy'), options=lambda sid:NS(session=sid))
            importer = Mock(return_value=module)
            runtime = RenderRuntime.load(selector,'legacy',importer=importer)
            importer.assert_called_once_with(expected)
            self.assertEqual(runtime.fps,rate)
            self.assertEqual(runtime.options('s','legacy').session,'s')
            with self.assertRaises(ValueError):
                runtime.options('s','other')
            with self.assertRaises(ValueError):
                RenderRuntime.load('dit-v2','legacy',importer=importer)

    async def test_cancelled_load_is_released_before_another_allocation(self):
        active = threading.Event()
        release = threading.Event()
        first = Mock()
        second = Mock()
        calls = []
        def load(backend, role):
            calls.append(role)
            if role == 'first':
                active.set()
                release.wait(2)
                return first
            first.retire.assert_called_once()
            return second

        loader = RenderLoader()
        with patch.object(RenderRuntime, 'load', side_effect=load):
            pending = asyncio.create_task(loader.prepare('dit-v2', 'first'))
            self.assertTrue(await asyncio.to_thread(active.wait, 2))
            pending.cancel()
            follow = asyncio.create_task(loader.prepare('dit-v2','second'))
            await asyncio.sleep(0)
            self.assertEqual(calls,['first'])
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await pending
            self.assertIs(await follow, second)
