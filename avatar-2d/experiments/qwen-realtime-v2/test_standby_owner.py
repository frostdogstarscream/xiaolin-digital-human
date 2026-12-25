"""Reentrant standby retirement must never address a replacement connection."""
import asyncio
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock

import test_session_lifecycle as fixtures
from session_lifecycle import STANDBY_RELEASED


class StandbyOwnerTests(unittest.IsolatedAsyncioTestCase):
    def example(self, verified=True):
        s = fixtures.LifetimeTests().standby()
        s.gateway.transport.verified_release = verified
        # Use real track queues under a mutable adapter for fault injection.
        s.player = NS(audio=s.player.audio, video=s.player.video)
        s.release_render = Mock()
        s.path_proof = NS(retired=AsyncMock(return_value=True)) if verified else None
        peer = s.pc

        async def finish():
            peer.connectionState = "closed"

        peer.close.side_effect = finish
        return s

    def swap(self, s, other, key):
        if key == "owner":
            s.gateway.owner = other
        elif key == "role":
            s.gateway.settings.value["avatar_id"] = "mock-willow"
        elif key == "revision":
            s.gateway.settings.value["revision"] = 2
        elif key in ("audio", "video"):
            setattr(s.player, key, getattr(other.player, key))
        elif key == "policy":
            s.gateway.transport = other.gateway.transport
        else:
            setattr(s, key, getattr(other, key))

    async def test_wait_cannot_transfer_proof_even_to_an_identical_role(self):
        for key in ("ws", "pc", "player", "audio", "video", "p", "role", "revision",
                    "owner", "path_proof", "release_render", "policy"):
            with self.subTest(key=key):
                s, other = self.example(), self.example()
                socket, peer = s.ws, s.pc

                async def change():
                    self.swap(s, other, key)
                    return True

                s.path_proof.retired.side_effect = change
                self.assertFalse(await s.release_standby())
                self.assertFalse(s.closed)
                socket.close.assert_not_called()
                peer.close.assert_not_called()
                other.ws.close.assert_not_called()
                other.pc.close.assert_not_called()

    async def test_only_a_boolean_receipt_can_authorize_cleanup(self):
        for result in (None, 0, 1, object()):
            with self.subTest(result=type(result).__name__):
                s = self.example()
                s.path_proof.retired.return_value = result
                self.assertFalse(await s.release_standby())
                self.assertFalse(s.closed)
                await s.close()

    async def test_disconnected_peer_and_missing_role_are_ineligible(self):
        for fault in ("offline", "role_missing", "role_empty"):
            with self.subTest(fault=fault):
                s = self.example()
                if fault == "offline":
                    s.pc.connectionState = "disconnected"
                elif fault == "role_missing":
                    s.gateway.settings.value.pop("avatar_id")
                else:
                    s.gateway.settings.value["avatar_id"] = " "
                self.assertFalse(await s.release_standby())
                s.path_proof.retired.assert_not_awaited()
                await s.close()

    async def test_closed_control_binding_is_checked_on_the_scheduled_send(self):
        s = self.example()
        original = s.lifetime._step

        async def defer(stage, operation, timeout):
            if stage == "socket_close":
                asyncio.get_running_loop().call_soon(s.gateway.settings.value.update, {"revision": 9})
            return await original(stage, operation, timeout)

        s.lifetime._step = defer
        self.assertTrue(await s.release_standby())
        s.ws.close.assert_awaited_once_with(code=1000)
        self.assertEqual(s.lifetime.counts["standby_binding_changed"], 1)

    async def test_invalid_tracks_or_socket_do_not_consume_a_proof(self):
        for fault in ("missing", "duplicate", "closed"):
            with self.subTest(fault=fault):
                s = self.example()
                if fault == "closed":
                    s.ws.closed = True
                else:
                    s.player.audio = None if fault == "missing" else s.player.video
                self.assertFalse(await s.release_standby())
                s.path_proof.retired.assert_not_called()

    async def test_late_swap_retires_only_the_original_resources(self):
        for verified in (False, True):
            for key in ("ws", "pc", "player", "audio", "video", "p", "role", "revision",
                        "owner", "path_proof", "release_render", "policy"):
                if key == "path_proof" and not verified:
                    continue
                with self.subTest(verified=verified, key=key):
                    s, other = self.example(verified), self.example(verified)
                    socket, peer, presenter, release = s.ws, s.pc, s.p, s.release_render
                    other.player.video._queue.put_nowait("other-video")
                    other.player.audio._queue.put("other-audio")
                    s.stop_listening.side_effect = lambda: self.swap(s, other, key)
                    self.assertTrue(await s.release_standby())
                    other.ws.close.assert_not_called()
                    other.pc.close.assert_not_called()
                    other.release_render.assert_not_called()
                    other.p.release_session_buffers.assert_not_called()
                    self.assertEqual(other.player.video._queue.qsize(), 1)
                    self.assertEqual(other.player.audio._queue.qsize(), 1)
                    socket.close.assert_awaited_once_with(code=1000)
                    peer.close.assert_awaited_once()
                    presenter.release_session_buffers.assert_called_once()
                    release.assert_called_once()

    async def test_change_during_release_invalidates_receipt(self):
        s = self.example()
        s.release_render.side_effect = lambda: setattr(s.gateway, "owner", object())
        self.assertTrue(await s.release_standby())
        s.ws.close.assert_awaited_once_with(code=1000)

    async def test_close_code_alone_does_not_prove_ownership(self):
        s = self.example()
        await s.close(code=STANDBY_RELEASED)
        s.ws.close.assert_awaited_once_with(code=1000)

    async def test_concurrent_proofs_retire_only_once(self):
        s = self.example()
        async def retire():
            await asyncio.sleep(0)
            return True
        s.path_proof.retired.side_effect = retire
        outcomes = await asyncio.gather(*(s.release_standby() for _ in range(12)))
        self.assertEqual(sum(outcomes), 1)
        s.pc.close.assert_awaited_once()
        s.release_render.assert_called_once()
        s.ws.close.assert_awaited_once_with(code=STANDBY_RELEASED)


class LocalHandoffTests(unittest.TestCase):
    def test_live_tracks_drain_before_confirming_the_original_socket(self):
        import aioice.ice
        import numpy as np
        from aiortc import RTCConfiguration, RTCPeerConnection
        from unittest.mock import patch

        async def verify(swap):
            config = RTCConfiguration(iceServers=[])
            receiver = RTCPeerConnection(config)
            s = fixtures.LifetimeTests().standby()
            s.gateway.transport.verified_release = True
            s.path_proof = NS(retired=AsyncMock(return_value=True))
            s.pc = RTCPeerConnection(config)
            producer = NS(release_session_buffers=Mock())
            s.p = producer
            s.player = fixtures.gw.XiaolinPlayer(producer)
            socket, replacement = s.ws, NS(closed=False, close=AsyncMock())

            def render(quit_event):
                # No camera, microphone, network ICE service or model.
                for number in range(150):
                    if quit_event.wait(.02):
                        return
                    s.player.push_video(np.full((96, 160, 3), number, dtype=np.uint8))
                    s.player.push_audio(np.zeros(320, dtype=np.int16))

            producer.render = render
            try:
                for kind in ("audio", "video"):
                    receiver.addTransceiver(kind, direction="recvonly")
                await receiver.setLocalDescription(await receiver.createOffer())
                await fixtures.gw.negotiate_media(s.pc, s.player, receiver.localDescription.sdp)
                self.assertEqual(fixtures.gw.selected_video_codec(s.pc.localDescription.sdp), "H264")
                await receiver.setRemoteDescription(s.pc.localDescription)
                frames = await asyncio.gather(*(r.track.recv() for r in receiver.getReceivers()))
                self.assertEqual({type(f).__name__ for f in frames}, {"VideoFrame", "AudioFrame"})
                worker = s.player._HumanPlayer__thread
                self.assertTrue(worker.is_alive())
                if swap:
                    s.stop_listening.side_effect = lambda: setattr(s, "ws", replacement)
                self.assertTrue(await s.release_standby())
                socket.close.assert_awaited_once_with(code=1000 if swap else STANDBY_RELEASED)
                replacement.close.assert_not_called()
                self.assertEqual(s.pc.connectionState, "closed")
                self.assertFalse(worker.is_alive())
                self.assertTrue(s.lifetime.media_released)
                producer.release_session_buffers.assert_called_once()
                for track in (s.player.audio, s.player.video):
                    self.assertTrue(track._queue.empty())
            finally:
                await s.close()
                await receiver.close()

        with patch.object(aioice.ice, "get_host_addresses", return_value=["127.0.0.1"]):
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                for swap in (False, True):
                    with self.subTest(swap=swap):
                        runner.run(asyncio.wait_for(verify(swap), 10))
