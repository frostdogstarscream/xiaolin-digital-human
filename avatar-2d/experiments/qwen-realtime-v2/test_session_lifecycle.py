"""Fault injection at the boundary between an aiohttp owner, RTC and the player."""
import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
import gateway50 as gw


def session():
    gateway = NS(settings=NS(value=dict(lipsync_backend="wav2lip", avatar_id="peizong")),
                 dlog=Mock(), renderer=NS(options=Mock(return_value=NS()),
                                          presenter=Mock(return_value=(Mock(), Mock()))),
                 loop=asyncio.get_running_loop(), fay_runner=Mock())
    ws = NS(closed=False, close=AsyncMock(), send_json=AsyncMock())
    s = gw.Session(gateway, ws, "visitor")
    gateway.owner = s
    return s


class LifetimeTests(unittest.IsolatedAsyncioTestCase):
    def standby(self):
        s = session()
        s.gateway.transport = NS(standby_release=True)
        s.stop_listening = AsyncMock()
        s.user_speaking = s.playback_active = s.awake = s.fay_active = False
        s.wake_listening = True
        s.player = gw.XiaolinPlayer(NS())
        s.p = NS(release_session_buffers=Mock())
        async def closed():
            s.pc.connectionState = "closed"
        s.pc = NS(getSenders=lambda: [], connectionState="connected", close=AsyncMock(side_effect=closed))
        return s

    async def test_standby_retires_only_after_media_cleanup(self):
        s = self.standby()
        async def verify(code):
            self.assertEqual(s.pc.connectionState,"closed")
            self.assertTrue(s.lifetime.media_released)
            s.p.release_session_buffers.assert_called_once_with()
            self.assertEqual(code,4012)
        s.ws.close.side_effect = verify
        self.assertTrue(await s.release_standby())
        self.assertFalse(await s.release_standby())
        await s.close()
        s.ws.close.assert_awaited_once_with(code=4012)

    async def test_verified_standby_checks_the_same_silent_owner_again_after_data_cleanup(self):
        for change in ('ok', 'no_proof', 'not_retired', 'replace', 'speaking', 'new_owner'):
            with self.subTest(change=change):
                s = self.standby()
                s.gateway.transport.verified_release = True

                async def retire():
                    if change == 'replace':
                        s.path_proof = object()
                    if change == 'speaking':
                        s.user_speaking = True
                    if change == 'new_owner':
                        s.gateway.owner = object()
                    return change != 'not_retired'

                if change != 'no_proof':
                    s.path_proof = NS(retired=retire)
                ok = change == 'ok'
                self.assertEqual(await s.release_standby(), ok)
                if not ok:
                    s.ws.close.assert_not_called()
                    await s.close()
                s.ws.close.assert_awaited_once_with(code=4012 if ok else 1000)

    async def test_active_or_stale_owner_cannot_request_standby_release(self):
        for attr,value in (("user_speaking",True), ("playback_active",True),
                           ("awake",True),("wake_listening",False),("fay_active",True),
                           ("pc",None),("player",None),("provider",NS())):
            s=self.standby()
            setattr(s,attr,value)
            self.assertFalse(await s.release_standby())
            self.assertFalse(s.closed)
        s=self.standby()
        s.idle.clear()
        self.assertFalse(await s.release_standby())
        s.idle.set()
        s.gateway.owner=object()
        self.assertFalse(await s.release_standby())
        s.gateway.owner=s
        s.gateway.transport.standby_release=False
        self.assertFalse(await s.release_standby())
        s.ws.close.assert_not_awaited()

    async def test_incomplete_retirement_falls_back_to_normal_close(self):
        for fault in ("peer","open","worker","listening","buffer"):
            with self.subTest(fault=fault):
                s=self.standby()
                if fault=="peer":
                    s.pc.close=AsyncMock(side_effect=RuntimeError())
                if fault=="open":
                    s.pc.close=AsyncMock()
                if fault=="worker":
                    s.player._HumanPlayer__thread=Mock(is_alive=Mock(return_value=True))
                if fault=="listening":
                    s.stop_listening=AsyncMock(side_effect=RuntimeError())
                if fault=="buffer":
                    s.p.release_session_buffers=Mock(side_effect=RuntimeError())
                await s.release_standby()
                s.ws.close.assert_awaited_once_with(code=1000)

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
        s.gateway.renderer.presenter.assert_not_called()

    async def test_closing_session_rejects_late_offer(self):
        s = session()
        await s.close()
        with self.assertRaises(web.HTTPConflict):
            await s.offer({"type":"offer", "sdp":"v=0"})
        s.gateway.renderer.presenter.assert_not_called()

    async def test_stop_cancels_background_tasks(self):
        s = session()
        job = s.background_task(asyncio.Event().wait())
        await asyncio.wait_for(s.close(), .4)
        self.assertTrue(job.cancelled())

    async def test_negotiation_failure_disposes_half_open_peer(self):
        s = session()
        pc = NS(close=AsyncMock(), connectionState="closed")
        with patch.object(gw.rtc_manager, 'RTCPeerConnection', return_value=pc), \
             patch.object(gw, 'XiaolinPlayer', return_value=None), \
             patch.object(gw, 'HumanPlayer', return_value=None), \
             patch.object(gw, 'negotiate_media', side_effect=ValueError("bad SDP")):
            with self.assertRaises(web.HTTPBadRequest):
                await s.offer({"type":"offer", "sdp":"v=0"})
        s.release_render.assert_called_once()
        self.assertTrue(s.closed)
        pc.close.assert_awaited_once()
        s.ws.close.assert_awaited_once()

    async def test_disconnect_during_negotiation_cannot_publish_a_stale_answer(self):
        s = session()
        pc = NS(close=AsyncMock())
        started = asyncio.Event()
        async def negotiate(*args, policy=None):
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

    async def test_close_ends_unfinished_candidate_gathering_only_on_retiring_peer(self):
        for state, present, needed in (("new",False,False), ("new",True,True),
                                       ("checking",True,True), ("completed",True,False),
                                       ("failed",True,False), ("closed",None,False)):
            s, order = session(), []
            s.pc = NS(iceConnectionState=state, remoteDescription=present,
                      addIceCandidate=AsyncMock(side_effect=lambda arg: order.append(arg)),
                      close=AsyncMock(side_effect=lambda: order.append("close")))
            await asyncio.gather(s.close(), s.close())
            self.assertEqual(order, [None, "close"] if needed else ["close"])
            self.assertEqual(s.lifetime.counts["ice_finished_on_close"], int(needed))

    async def test_failed_end_of_candidates_still_closes_transport_and_websocket(self):
        s = session()
        s.pc = NS(iceConnectionState="checking", close=AsyncMock(),
                  addIceCandidate=AsyncMock(side_effect=ConnectionError()))
        await s.close()
        self.assertEqual(s.lifetime.counts["ice_finish_errors"], 1)
        s.pc.close.assert_awaited_once()
        s.ws.close.assert_awaited_once()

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


    async def test_early_render_does_not_start_a_clock_and_reuses_the_worker(self):
        import threading
        launched = threading.Event()
        def render(quit_event):
            launched.set()
            quit_event.wait(3)
        presenter = NS(render=render, opt=NS(avatar_id='peizong'))
        with patch.object(gw.kiosk, 'PEIZONG', True), patch.dict(gw.os.environ, PEIZONG_EARLY_RENDER='1'):
            player = gw.XiaolinPlayer(presenter)
            try:
                player.prepare_render()
                demand = presenter.media_demand
                self.assertTrue(await asyncio.to_thread(launched.wait, 1))
                worker = player._HumanPlayer__thread
                player.prepare_render()
                self.assertIs(presenter.media_demand, demand)
                self.assertFalse(demand.is_set())
                for track in (player.audio, player.video):
                    self.assertFalse(hasattr(track, '_timestamp'))
                    self.assertTrue(track._queue.empty())
                    player._start(track)
                    self.assertTrue(demand.is_set())
                    self.assertIs(worker, player._HumanPlayer__thread)
            finally:
                player.audio.stop()
                player.video.stop()
                if worker := player._HumanPlayer__thread:
                    await asyncio.to_thread(worker.join, 1)
                    self.assertFalse(worker.is_alive())

    async def test_offer_abandoned_before_any_track_releases_warmup_worker(self):
        s = session()
        s.p = NS(render=lambda stop: stop.wait(4), flush_talk=Mock(), opt=NS(avatar_id='peizong'),
                 release_session_buffers=Mock())
        with patch.object(gw.kiosk, 'PEIZONG', True), patch.dict(gw.os.environ, PEIZONG_EARLY_RENDER='1'):
            s.player = gw.XiaolinPlayer(s.p)
            s.player.prepare_render()
            worker = s.player._HumanPlayer__thread
            await asyncio.wait_for(s.close(), 1.5)
        self.assertEqual(s.lifetime.counts["stop_listening_errors"], 0)
        self.assertFalse(s.p.media_demand.is_set())
        self.assertFalse(worker.is_alive())
        s.p.release_session_buffers.assert_called_once()
        self.assertEqual(s.lifetime.counts['render_join_timeouts'], 0)

    async def test_no_early_render_when_disabled_or_outside_dedicated_kiosk(self):
        for enabled, flag, avatar in [(False,'1','peizong'), (True,'0','peizong'), (True,'1','xiaolin')]:
            with patch.object(gw.kiosk, 'PEIZONG', enabled), patch.dict(gw.os.environ, PEIZONG_EARLY_RENDER=flag):
                p = NS(opt=NS(avatar_id=avatar), render=Mock())
                player = gw.XiaolinPlayer(p)
                player.prepare_render()
                self.assertFalse(hasattr(p, 'media_demand'))
                self.assertIsNone(player._HumanPlayer__thread)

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

    async def test_only_closed_peer_releases_late_frames_and_retransmits_once(self):
        s = session()
        s.stop_listening = AsyncMock()
        s.player = gw.XiaolinPlayer(NS())
        s.p = NS(release_session_buffers=Mock())
        senders = [NS(_RTCRtpSender__rtp_history={8: bytes(1190)}) for _ in range(2)]
        pacer = NS(detach=Mock())
        async def peer_end():
            s.p.release_session_buffers.assert_not_called()
            pacer.detach.assert_not_called()
            self.assertTrue(all(t._RTCRtpSender__rtp_history for t in senders))
            for track in (s.player.audio, s.player.video):
                track._queue.put((None, None))
            s.pc.connectionState = "closed"
        s.pc = NS(getSenders=lambda: senders, video_pacer=pacer,
                  connectionState="connected", close=AsyncMock(side_effect=peer_end))
        await asyncio.gather(s.close(), s.close())
        s.p.release_session_buffers.assert_called_once_with()
        self.assertTrue(all(not t._RTCRtpSender__rtp_history for t in senders))
        self.assertTrue(s.player.video._queue.empty() and s.player.audio._queue.empty())
        pacer.detach.assert_called_once_with(s.pc)
        self.assertFalse(s.lifetime.counts["media_release_errors"])

    async def test_partial_close_does_not_release_media_in_use(self):
        for failure, state in ((ConnectionError(), "closed"), (None, "disconnected"),
                               (asyncio.CancelledError(), "closed")):
            with self.subTest(failure=failure, state=state):
                s = session()
                s.stop_listening = AsyncMock()
                s.p = NS(release_session_buffers=Mock())
                s.pc = NS(connectionState=state, getSenders=Mock(return_value=[]),
                          close=AsyncMock(side_effect=failure))
                await s.close()
                s.p.release_session_buffers.assert_not_called()
                s.pc.getSenders.assert_not_called()
                s.ws.close.assert_awaited_once()

    async def test_worker_that_has_not_exited_keeps_its_render_buffers(self):
        s = session()
        s.stop_listening = AsyncMock()
        s.player = gw.XiaolinPlayer(NS())
        s.p = NS(release_session_buffers=Mock())
        s.player._HumanPlayer__thread = Mock(is_alive=Mock(return_value=True))
        await s.close()
        self.assertEqual(s.lifetime.counts["render_join_timeouts"], 1)
        s.p.release_session_buffers.assert_not_called()
        s.ws.close.assert_awaited_once()

    async def test_finished_cleanup_does_not_retain_dropped_session(self):
        import weakref
        s = session()
        lifetime, owner = s.lifetime, weakref.ref(s)
        await gw.Gateway.release_session(s.gateway, s)
        self.assertIsNone(s.gateway.owner)
        del s
        await asyncio.sleep(0)
        self.assertIsNone(owner())
        self.assertIsNone(lifetime.session)

    async def test_probe_close_exception_cannot_leave_the_display_owned(self):
        s = session()
        s.performance = NS(close=Mock(side_effect=RuntimeError("observer")))
        s.pc = NS(close=AsyncMock())
        await gw.Gateway.release_session(s.gateway, s)
        self.assertIsNone(s.gateway.owner)
        s.pc.close.assert_awaited_once()
        s.ws.close.assert_awaited_once()
        self.assertEqual(s.lifetime.counts['observer_close_errors'], 1)

    async def test_cancelled_sleep_still_closes_detached_connection(self):
        s = session()
        entered, release = asyncio.Event(), asyncio.Event()
        async def read():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                entered.set()
                await release.wait()
        provider = s.provider = NS(close=AsyncMock())
        s.reader = asyncio.create_task(read())
        await asyncio.sleep(0)
        sleep = asyncio.create_task(s.stop_provider())
        await asyncio.wait_for(entered.wait(), .5)
        self.assertIsNone(s.provider)
        sleep.cancel()
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await sleep
        await asyncio.wait_for(s.close(), 1.)
        provider.close.assert_awaited_once()
        self.assertTrue(s.closed)

    async def test_old_provider_close_cannot_disconnect_next_connection(self):
        s = session()
        entered, release = asyncio.Event(), asyncio.Event()
        async def close_old():
            entered.set()
            await release.wait()
        s.provider = NS(close=close_old)
        sleep = asyncio.create_task(s.stop_provider())
        await asyncio.wait_for(entered.wait(), .5)
        active = s.provider = NS(close=AsyncMock())
        release.set()
        await sleep
        self.assertIs(s.provider, active)
        active.close.assert_not_awaited()
        s.ws.send_json.assert_not_awaited()
        await s.close()
        active.close.assert_awaited_once()

    async def test_hung_operation_cannot_hold_up_next_resource(self):
        s = session()
        finishing, release = asyncio.Event(), asyncio.Event()
        async def slow():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                finishing.set()
                await release.wait()
        task = asyncio.create_task(s.lifetime._step("fake", slow, .02))
        try:
            await asyncio.wait_for(finishing.wait(), .4)
            await asyncio.sleep(.02)
            self.assertTrue(task.done())
            self.assertEqual(s.lifetime.counts['fake_timeouts'], 1)
        finally:
            release.set()
            await asyncio.wait_for(task, .4)

    async def test_manual_stop_after_long_answer_starts_a_full_listening_window(self):
        s = session()
        s.awake = s.wake_listening = s.playback_active = True
        s.turn = dict(id='long',source='voice')
        s.response = 'long-reply'
        s.jobs['long-reply'] = dict(id=s.response,turn=s.turn,text='测试',audio_bytes=3800000)
        s.p = NS(asr=NS(queue=asyncio.Queue()),motion=None,flush_talk=Mock())
        s.gateway.settings.value['idle_timeout_seconds'] = 30
        s.sleep_voice = AsyncMock()
        s.wake_activity = gw.time.monotonic() - 60.
        await s.interrupt(source='manual')
        await gw.Gateway.monitor_session(s.gateway, s, None)
        s.sleep_voice.assert_not_awaited()
        self.assertLess(gw.time.monotonic() - s.wake_activity, 1.)
        s.wake_activity -= 29.
        await gw.Gateway.monitor_session(s.gateway, s, None)
        s.sleep_voice.assert_not_awaited()
        s.wake_activity -= 2.
        await gw.Gateway.monitor_session(s.gateway, s, None)
        s.sleep_voice.assert_awaited_once()
        await s.close()

    async def test_model_done_with_an_empty_inference_queue_is_not_finished_playback(self):
        s = session()
        s.awake = s.wake_listening = s.playback_active = True
        s.p = NS(asr=NS(queue=asyncio.Queue()),motion=None,flush_talk=Mock())
        s.wake_activity = gw.time.monotonic() - 60.
        s.sleep_voice = AsyncMock()
        await gw.Gateway.monitor_session(s.gateway, s, None)
        s.sleep_voice.assert_not_awaited()
        await s.close()


class AbandonedIceTests(unittest.TestCase):
    """Real aiortc/aioice on IPv4 loopback, with no discovery server or media."""

    def test_half_trickle_offer_has_no_pending_checks_or_retries_after_close(self):
        import re
        import aioice.ice
        from aiortc import RTCPeerConnection, RTCConfiguration, RTCSessionDescription

        async def exercise():
            loop = asyncio.get_running_loop()
            errors = []
            loop.set_exception_handler(lambda _, event: errors.append(type(event.get('exception')).__name__))
            # A local silent socket models a browser that never applies its answer.
            sink, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, local_addr=('127.0.0.1',0))
            pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            try:
                peer.addTransceiver('audio', direction='recvonly')
                await peer.setLocalDescription(await peer.createOffer())
                sdp = peer.localDescription.sdp.replace('a=end-of-candidates\r\n', '')
                port = sink.get_extra_info('sockname')[1]
                sdp, found = re.subn(r'127\.0\.0\.1 [0-9]+ typ host', f'127.0.0.1 {port} typ host', sdp)
                self.assertEqual(found, 1)
                await peer.close()
                s = session()
                s.pc = pc
                await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type='offer'))
                await pc.setLocalDescription(await pc.createAnswer())
                await asyncio.sleep(.08)
                self.assertEqual(pc.iceConnectionState, 'checking')
                pending = [task for task in asyncio.all_tasks()
                           if task.get_coro().__qualname__ in ('Connection.check_start','RTCPeerConnection.__connect')]
                self.assertTrue(pending)
                await s.close()
                self.assertEqual(pc.connectionState, 'closed')
                self.assertEqual(s.lifetime.counts['ice_finished_on_close'], 1)
                # A transaction left behind would retry on the closed UDP socket after 500 ms.
                await asyncio.sleep(.6)
                self.assertEqual(errors, [])
                self.assertTrue(all(t.done() for t in pending))
            finally:
                sink.close()
                await peer.close()
                await pc.close()
                loop.set_exception_handler(None)

        # Use the server's loop also on Windows.
        with patch.object(aioice.ice, "get_host_addresses", return_value=["127.0.0.1"]):
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                runner.run(asyncio.wait_for(exercise(), 6))


class FollowupRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_stalled_followup_returns_to_wake_without_dropping_video_or_replaying(self):
        s = session()
        s.gateway.lifecycle_counts = s.lifetime.counts
        s.gateway.settings.value.update(model=gw.SEED_MODEL, wake_word='你好范总')
        pc = s.pc = NS(connectionState='connected', close=AsyncMock())
        s.p = NS(asr=NS(queue=asyncio.Queue()), motion=None, flush_talk=Mock(),
                 error=None, stats={'video_frames':7})
        old = s.provider = NS(close=AsyncMock(), input_progress=Mock(return_value=(1.,2.,0)),
                              append_pcm=Mock())
        s.turn = dict(id='cancelled', source='voice', cancelled=True)
        s.awake = s.wake_listening = True
        s.turn_watch.awaiting_followup(s,gw.time.monotonic()-6.1)
        with patch.object(gw.kiosk, 'PEIZONG', True):
            await gw.Gateway.monitor_session(s.gateway, s, None)
        self.assertIs(s.gateway.owner, s)
        self.assertIs(s.pc,pc)
        pc.close.assert_not_called()
        self.assertTrue(s.wake_listening)
        self.assertFalse(s.awake)
        self.assertFalse(s.user_speaking)
        self.assertIsNone(s.provider)
        self.assertIsNone(s.turn_watch.followup)
        self.assertEqual(s.lifetime.counts['followup_timeout'],1)
        messages = [c.args[0] for c in s.ws.send_json.await_args_list]
        self.assertEqual([m['type'] for m in messages],['provider_stopped','wake_state','error'])
        self.assertEqual(messages[1]['state'],'waiting')
        self.assertIn('重新唤醒',messages[2]['message'])
        old.append_pcm.assert_not_called()
        old.close.assert_awaited_once()
        await s.close()
        pc.close.assert_awaited_once()

    async def test_obsolete_reader_never_picks_up_the_replacement_socket(self):
        s = session()
        old = NS(receive=AsyncMock(side_effect=AssertionError('old reader resumed')))
        current = s.provider = NS(receive=AsyncMock(side_effect=AssertionError('stolen reader')),
                                  close=AsyncMock())
        await s.receive_provider(old)
        old.receive.assert_not_called()
        current.receive.assert_not_called()
        self.assertIs(s.provider,current)
        s.ws.send_json.assert_not_awaited()
        await s.close()


class ProviderHandoffTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s = s = session()
        self.old = s.provider = NS(close=AsyncMock())
        self.original = s.reader = asyncio.create_task(asyncio.Event().wait())
        self.new = NS(connect=AsyncMock(), close=AsyncMock())
        s.receive_provider = AsyncMock(side_effect=self.read)
        s.inputs = {'old':42}

    async def read(self, owner):
        await asyncio.Event().wait()

    async def settle(self):
        await asyncio.gather(*tuple(self.s.lifetime.retiring))

    async def asyncTearDown(self):
        await self.s.lifetime.retire_provider()
        await self.settle()

    async def test_switch_retires_the_previous_reader_and_preserves_rtc(self):
        s = self.s
        pc = s.pc = object()
        self.assertTrue(await s.lifetime.replace_for_question(self.old,self.new,lambda: True))
        await self.settle()
        self.assertTrue(self.original.cancelled())
        self.old.close.assert_awaited_once()
        s.receive_provider.assert_awaited_once_with(self.new)
        self.assertIs(s.provider,self.new)
        self.assertIs(s.pc,pc)
        self.assertFalse(s.inputs)
        self.new.close.assert_not_awaited()

    async def test_late_dial_closed_if_command_or_epoch_changed(self):
        self.assertFalse(await self.s.lifetime.replace_for_question(self.old,self.new,lambda: False))
        await self.settle()
        self.new.close.assert_awaited_once()
        self.assertIs(self.s.provider,self.old)
        self.assertFalse(self.original.done())
        self.assertTrue(self.s.inputs)

    async def test_failed_or_slow_dial_keeps_existing_model(self):
        for cause in (ConnectionError(), asyncio.Event().wait):
            fresh = NS(connect=AsyncMock(side_effect=cause), close=AsyncMock())
            self.assertFalse(await self.s.lifetime.replace_for_question(self.old,fresh,lambda: True,.025))
            await self.settle()
            fresh.close.assert_awaited_once()
            self.assertIs(self.s.provider,self.old)
            self.assertFalse(self.original.done())

    async def test_disconnect_cancels_pending_handoff_without_leaking_sockets(self):
        entered = asyncio.Event()
        async def slow():
            entered.set()
            await asyncio.Event().wait()
        self.new.connect.side_effect = slow
        t = asyncio.create_task(self.s.lifetime.replace_for_question(self.old,self.new,lambda: True))
        await entered.wait()
        t.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await t
        await self.settle()
        self.new.close.assert_awaited_once()
        self.old.close.assert_not_awaited()
        self.s.receive_provider.assert_not_awaited()
