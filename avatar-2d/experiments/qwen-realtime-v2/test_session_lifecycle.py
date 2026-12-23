"""Fault injection at the boundary between an aiohttp owner, RTC and the player."""
import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
import gateway50 as gw


def session():
    gateway = NS(settings=NS(value=dict(lipsync_backend="wav2lip", avatar_id="peizong")),
                 dlog=Mock(), assets=object(), engine=NS(options=Mock(return_value=NS()), Presenter=Mock()),
                 loop=asyncio.get_running_loop(), fay_runner=Mock())
    ws = NS(closed=False, close=AsyncMock(), send_json=AsyncMock())
    s = gw.Session(gateway, ws, "visitor")
    gateway.owner = s
    return s


class LifetimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_close_releases_every_resource_even_if_provider_close_fails(self):
        s = session()
        s.stop_listening = AsyncMock(side_effect=RuntimeError("provider down"))
        pc = s.pc = NS(close=AsyncMock())
        await asyncio.gather(s.close(), s.close())
        pc.close.assert_awaited_once()
        s.ws.close.assert_awaited_once()
        s.stop_listening.assert_awaited_once()
        self.assertTrue(s.closed)

    async def test_close_caller_cancel_does_not_abandon_cleanup(self):
        s = session()
        started, finish = asyncio.Event(), asyncio.Event()
        async def stop():
            started.set()
            await finish.wait()
        s.stop_listening = stop
        pc = s.pc = NS(close=AsyncMock())
        owner = asyncio.create_task(s.close())
        await started.wait()
        owner.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await owner
        finish.set()
        await asyncio.wait_for(s.close(), .4)
        pc.close.assert_awaited_once()
        s.ws.close.assert_awaited_once()

    async def test_credentials_rechecked_after_offer_body(self):
        s = session()
        s.offer = AsyncMock(return_value=dict(type="answer"))
        s.gateway.authorize = lambda req: gw.Gateway.authorize(s.gateway, req)
        async def body():
            s.gateway.owner = session()
            return {"type": "offer", "sdp": "v=0"}
        req = NS(headers={"X-Demo-Session":s.id}, json=body)
        with self.assertRaises(web.HTTPForbidden):
            await gw.Gateway.offer(s.gateway, req)
        s.offer.assert_not_awaited()

    async def test_malformed_offer_does_not_allocate_media(self):
        s = session()
        for data in (None, {}, {"sdp":None}, {"type":"answer", "sdp":"v=0"}):
            with self.assertRaises(web.HTTPBadRequest):
                await s.offer(data)
        s.gateway.engine.Presenter.assert_not_called()

    async def test_closing_session_rejects_late_offer(self):
        s = session()
        await s.close()
        with self.assertRaises(web.HTTPConflict):
            await s.offer({"type":"offer", "sdp":"v=0"})
        s.gateway.engine.Presenter.assert_not_called()

    async def test_stop_cancels_background_tasks(self):
        s = session()
        job = s.background_task(asyncio.Event().wait())
        await asyncio.wait_for(s.close(), .4)
        self.assertTrue(job.cancelled())

    async def test_negotiation_failure_disposes_half_open_peer(self):
        s = session()
        pc = NS(close=AsyncMock())
        with patch.object(gw.rtc_manager, 'RTCPeerConnection', return_value=pc), \
             patch.object(gw, 'XiaolinPlayer', return_value=None), \
             patch.object(gw, 'HumanPlayer', return_value=None), \
             patch.object(gw, 'negotiate_media', side_effect=ValueError("bad SDP")):
            with self.assertRaises(web.HTTPBadRequest):
                await s.offer({"type":"offer", "sdp":"v=0"})
        self.assertTrue(s.closed)
        pc.close.assert_awaited_once()
        s.ws.close.assert_awaited_once()

    async def test_disconnect_during_negotiation_cannot_publish_a_stale_answer(self):
        s = session()
        pc = NS(close=AsyncMock())
        started = asyncio.Event()
        async def negotiate(*args):
            started.set()
            await asyncio.sleep(1)
        with patch.object(gw.rtc_manager, 'RTCPeerConnection', return_value=pc), \
             patch.object(gw, 'XiaolinPlayer', return_value=None), \
             patch.object(gw, 'HumanPlayer', return_value=None), \
             patch.object(gw, 'negotiate_media', side_effect=negotiate):
            offer = asyncio.create_task(s.offer({"type":"offer", "sdp":"v=0"}))
            await asyncio.wait_for(started.wait(), .4)
            await asyncio.wait_for(s.close(), .4)
            result, = await asyncio.gather(offer, return_exceptions=True)
        self.assertIsInstance(result, (asyncio.CancelledError, web.HTTPConflict))
        pc.close.assert_awaited_once()

    async def test_bootstrap_error_releases_session_before_next_window(self):
        import tempfile
        from collections import Counter
        with tempfile.TemporaryDirectory() as tmp:
            gateway = gw.Gateway.__new__(gw.Gateway)
            gateway.settings = NS(value={}, directory=tmp)
            gateway.dlog = Mock()
            gateway.owner_lock = asyncio.Lock()
            gateway.owner = None
            gateway.fay_runner = Mock()
            gateway.lifecycle_counts = Counter()
            gateway.refresh_fay_state = AsyncMock(side_effect=ValueError("initialization failed"))
            ws = NS(closed=False, prepare=AsyncMock(), close=AsyncMock())
            with patch.object(web, "WebSocketResponse", return_value=ws):
                with self.assertRaises(ValueError):
                    await gateway.socket(NS(query={}, headers={}))
            self.assertIsNone(gateway.owner)
            ws.close.assert_awaited_once()
            self.assertEqual(gateway.lifecycle_counts["opened"], 1)
            self.assertEqual(gateway.lifecycle_counts["closed"], 1)

    async def test_no_offer_and_ice_timeouts_are_independent(self):
        s = session()
        watch = s.lifetime.watch
        t = s.created_at
        self.assertIsNone(watch.inspect(s, t + 19))
        self.assertEqual(watch.inspect(s, t + 20), "rtc_absent_timeout")
        s.pc = NS(connectionState="connecting")
        self.assertIsNone(watch.inspect(s, t + 21))
        self.assertIsNone(watch.inspect(s, t + 55))
        self.assertEqual(watch.inspect(s, t + 56), "rtc_connecting_timeout")
        s.pc.connectionState = "failed"
        self.assertEqual(watch.inspect(s, t + 57), "rtc_failed")

    async def test_short_disconnect_does_not_take_ownership_from_active_window(self):
        s = session()
        watch = s.lifetime.watch
        s.pc = NS(connectionState='connected')
        s.p = NS(error=None, stats={"video_frames": 44})
        self.assertIsNone(watch.inspect(s, 1))
        s.pc.connectionState = "disconnected"
        self.assertIsNone(watch.inspect(s, 3))
        self.assertIsNone(watch.inspect(s, 12))
        s.pc.connectionState = "connected"
        self.assertIsNone(watch.inspect(s, 13))
        self.assertIsNone(watch.inspect(s, 24))
        s.p.stats["video_frames"] += 1
        self.assertIsNone(watch.inspect(s, 25))
        self.assertEqual(watch.inspect(s, 37), "render_stalled")
        s.p.error = "Example"
        self.assertEqual(watch.inspect(s, 38), "render_failed")

    async def test_old_cleanup_never_drops_new_owner(self):
        s = session()
        s.gateway.owner = new = session()
        await gw.Gateway.release_session(s.gateway, s)
        self.assertIs(s.gateway.owner, new)
        self.assertFalse(new.closed)

    async def test_failed_peer_cleanup_still_releases_ws(self):
        s = session()
        s.pc = NS(close=AsyncMock(side_effect=RuntimeError("peer")))
        await s.close(code=4001)
        self.assertEqual(s.lifetime.counts["peer_close_errors"], 1)
        s.ws.close.assert_awaited_once_with(code=4001)

    async def test_identical_offer_while_connected_never_steals_session(self):
        s = session()
        s.pc = NS(close=AsyncMock(), connectionState="connected")
        with self.assertRaises(web.HTTPConflict):
            await s.offer({"sdp": "v=0"})
        s.pc.close.assert_not_awaited()
        self.assertFalse(s.closed)


    async def test_paired_buffers_and_last_track_shutdown(self):
        import threading
        with patch.object(gw.kiosk, 'PEIZONG', True):
            player = gw.XiaolinPlayer(NS())
            for _ in range(4):
                player.audio._queue.put((None, None))
            player.video._queue.put((None, None))
            self.assertEqual(player.get_buffer_size(), 4)
            worker = Mock()
            worker.is_alive.return_value = True
            stop = threading.Event()
            player._HumanPlayer__started = {player.audio, player.video}
            player._HumanPlayer__thread = worker
            player._HumanPlayer__thread_quit = stop
            player.audio.stop()
            self.assertFalse(stop.is_set())
            player.video.stop()
            self.assertTrue(stop.is_set())
            worker.join.assert_not_called()
            s = session()
            s.player = player
            worker.is_alive.return_value = False
            await s.close()
            worker.join.assert_called_once()
