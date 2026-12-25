"""Cross-branch standby receipts with a synthetic two-track adapter."""
import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from render_backend import Delivery, RenderCapabilities
import test_session_lifecycle as fixtures
from session_lifecycle import STANDBY_RELEASED


class Handoff(unittest.IsolatedAsyncioTestCase):
    def example(self):
        s = fixtures.session()
        s.gateway.transport = NS(standby_release=True)
        s.stop_listening = AsyncMock()
        s.user_speaking = s.playback_active = s.awake = s.fay_active = False
        s.wake_listening = True
        spec = RenderCapabilities("mock-amber", Delivery.SERVER, 50, 16000, True, "session", True)
        s.media = NS(capabilities=spec, tracks=NS(audio=object(), video=object()),
                     stop=AsyncMock(return_value=True), release=Mock(return_value=True))

        async def closed():
            s.pc.connectionState = "closed"

        s.pc = NS(getSenders=lambda: [], connectionState="connected", close=AsyncMock(side_effect=closed))
        return s

    async def test_good_release_can_discard_track_handles(self):
        s = self.example()
        def release():
            s.media.tracks = None
            return True
        s.media.release.side_effect = release
        self.assertTrue(await s.release_standby())
        s.ws.close.assert_awaited_once_with(code=STANDBY_RELEASED)
        s.media.stop.assert_awaited_once()
        s.media.release.assert_called_once()

    async def test_failed_stop_cannot_confirm_a_new_owner(self):
        for result in (None, False, 1):
            with self.subTest(result=result):
                s = self.example()
                s.media.stop.return_value = result
                self.assertTrue(await s.release_standby())
                s.ws.close.assert_awaited_once_with(code=1000)

    async def test_release_must_be_confirmed(self):
        for result in (None, False, 1):
            with self.subTest(result=result):
                s = self.example()
                s.media.release.return_value = result
                self.assertTrue(await s.release_standby())
                s.ws.close.assert_awaited_once_with(code=1000)

    async def test_ineligible_medium_keeps_healthy_connection(self):
        for mode in ("no_audio", "no_video", "local", "external"):
            with self.subTest(mode=mode):
                s = self.example()
                if mode.startswith("no_"):
                    setattr(s.media.tracks, mode[3:], None)
                else:
                    delivery, owner = ((Delivery.LOCAL, "client") if mode == "local"
                                       else (Delivery.EXTERNAL, "backend"))
                    s.media.capabilities = RenderCapabilities("mock-cyan", delivery, 30, 16000,
                                                              True, owner, False)
                self.assertFalse(await s.release_standby())
                self.assertFalse(s.closed)
                s.ws.close.assert_not_awaited()
                await s.close()

    async def test_pending_child_blocks_receipt(self):
        s = self.example()
        entered, leave = asyncio.Event(), asyncio.Event()
        async def persist():
            try:
                entered.set()
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await leave.wait()
        child = s.lifetime.background(persist())
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.assertTrue(await s.release_standby())
            self.assertEqual(s.lifetime.counts["background_timeouts"], 1)
            s.ws.close.assert_awaited_once_with(code=1000)
        finally:
            leave.set()
            await asyncio.wait_for(child, 2)

    async def test_concurrent_standby_does_not_signal_twice(self):
        s = self.example()
        results = await asyncio.gather(*(s.release_standby() for _ in range(15)))
        self.assertEqual(sum(results), 1)
        s.ws.close.assert_awaited_once_with(code=STANDBY_RELEASED)
        s.media.stop.assert_awaited_once()
        s.media.release.assert_called_once()

    async def test_owner_change_during_shutdown_blocks_old_receipt(self):
        s = self.example()
        def switched():
            s.gateway.owner = object()
            return True
        s.media.release.side_effect = switched
        self.assertTrue(await s.release_standby())
        s.ws.close.assert_awaited_once_with(code=1000)
