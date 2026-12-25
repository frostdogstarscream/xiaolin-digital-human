"""One real offer handler, two independent fictional server media plugins."""
import asyncio
import gc
import importlib.util
from pathlib import Path
import sys
import unittest
import weakref
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web

import gateway50 as gw
from media_session import ServerMediaRoutes, ServerRequest
from render_backend import Delivery, RenderCapabilities, RenderRegistry
from test_session_lifecycle import session


class Track:
    pass


class FakeMedia:
    capabilities = RenderCapabilities("shape", Delivery.SERVER, 50, 16000, True, "session", False)

    def __init__(self):
        self.tracks = NS(audio=Track(), video=Track())
        self.chunk = 320
        self.generation = 1
        self.motion, self.error, self.stats = None, None, {}
        self.queue_depth = Mock(return_value=0)
        self.can_request_motion = Mock(return_value=False)
        self.request_motion = Mock()
        self.idle = Mock(return_value=True)
        self.enqueue = Mock()
        self.cancel = Mock()
        self.switch_assets = Mock(return_value=False)
        self.stop = AsyncMock(return_value=True)
        self.release = Mock(return_value=True)


def routes(factory, mapping=None):
    registry = RenderRegistry()
    registry.register(FakeMedia.capabilities, factory)
    return ServerMediaRoutes(registry, mapping or {"studio-amber": "shape"})


def request(avatar="studio-amber"):
    return ServerRequest(avatar, "test-session", Mock())


def mounted(factory):
    owner = session()
    owner.gateway.settings.value.update(avatar_id="studio-amber", wake_word="实验室琥珀")
    owner.gateway.media_routes = routes(factory)
    return owner


class BindingTests(unittest.IsolatedAsyncioTestCase):
    async def test_mounted_host_never_prepares_legacy_gpu_or_poster(self):
        host = NS(media_routes=routes(AsyncMock()), render_loader=Mock(),
                  configure_video=Mock(), _build_posters=Mock())
        await gw.Gateway._prepare_media(host, {"avatar_id": "studio-amber"})
        self.assertEqual((host.preopen_video, host.posters, host.poster_jpeg), (False, {}, b""))
        host.render_loader.prepare.assert_not_called()
        host.configure_video.assert_not_called()
        host._build_posters.assert_not_called()
        with self.assertRaises(ValueError):
            await gw.Gateway._prepare_media(host, {"avatar_id": "unbound"})

    async def test_no_retarget_in_settings(self):
        host = NS(settings_lock=asyncio.Lock(), media_routes=routes(AsyncMock()),
                  settings=NS(value={"avatar_id": "studio-amber", "lipsync_backend": "shape"}))
        for patch_value in ({"avatar_id": "studio-blue"}, {"lipsync_backend": "other"}):
            with self.assertRaisesRegex(ValueError, "Host owns"):
                await gw.Gateway._apply_settings_locked(host, patch_value)

    async def test_late_timeout_aborts_before_registration(self):
        media = FakeMedia()

        async def stubborn(_):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return media

        owner = mounted(stubborn)
        real_wait = asyncio.wait_for

        async def short(coro, timeout):
            return await real_wait(coro, .04 if timeout == 15 else timeout)

        with patch.object(asyncio, "wait_for", short), self.assertRaises(web.HTTPGatewayTimeout):
            await owner.offer({"sdp": "v=0"})
        await asyncio.gather(*owner.lifetime.late)
        self.assertIsNone(owner.media)
        self.assertIsNone(owner.pc)
        self.assertTrue(owner.closed)
        media.stop.assert_awaited_once()
        media.release.assert_called_once()

    async def test_revoked_after_answer_is_closed(self):
        media = FakeMedia()
        owner = mounted(AsyncMock(return_value=media))
        pc = NS(close=AsyncMock(), connectionState="closed")

        async def revoke(*args, **kwargs):
            owner.gateway.media_routes = None

        with patch.object(gw.rtc_manager, "RTCPeerConnection", return_value=pc), \
             patch.object(gw, "negotiate_media", revoke), self.assertRaises(web.HTTPConflict):
            await owner.offer({"sdp": "v=0"})
        pc.close.assert_awaited_once()
        media.stop.assert_awaited_once()
        media.release.assert_called_once()

    async def test_disposal_requires_explicit_stop_acknowledgement(self):
        for field in ("chunk", "capabilities"):
            media = FakeMedia()
            setattr(media, field, 0)
            media.stop.return_value = "pending"
            with self.assertRaises(ValueError):
                await routes(AsyncMock(return_value=media)).open(request())
            media.stop.assert_awaited_once()
            media.release.assert_not_called()

    def test_delivery_and_clock_before_allocation(self):
        for fields in (dict(delivery=Delivery.LOCAL, resource_owner="client"),
                       dict(delivery=Delivery.EXTERNAL, resource_owner="backend"),
                       dict(can_cancel=False), dict(sample_rate=24000)):
            factory = AsyncMock()
            registry = RenderRegistry()
            registry.register(replace(FakeMedia.capabilities, **fields), factory)
            with self.assertRaises(ValueError):
                ServerMediaRoutes(registry, {"studio-amber": "shape"})
            factory.assert_not_called()

    async def test_registration_is_copied_and_cannot_be_extended_by_client(self):
        mapping = {"studio-amber": "shape"}
        factory = AsyncMock(side_effect=lambda *_: FakeMedia())
        host = routes(factory, mapping)
        mapping["studio-blue"] = "shape"
        with self.assertRaises(ValueError):
            await host.open(request("studio-blue"))
        factory.assert_not_called()
        media = await host.open(request())
        media.stop.assert_not_called()
        factory.assert_awaited_once()

    async def test_invalid_contract_never_attaches(self):
        for attr, value in (("generation", False), ("chunk", 0),
                            ("tracks", NS(video=Track())), ("tracks", NS(audio=1, video=2))):
            media = FakeMedia()
            setattr(media, attr, value)
            with self.assertRaises((ValueError, TypeError)):
                await routes(AsyncMock(return_value=media)).open(request())
            media.stop.assert_awaited_once()
            media.release.assert_called_once()
        media = FakeMedia()
        media.tracks.video = media.tracks.audio
        with self.assertRaises(ValueError):
            await routes(AsyncMock(return_value=media)).open(request())
        media.release.assert_called_once()

    async def test_same_media_or_one_track_never_crosses_roles(self):
        active, shadow = FakeMedia(), FakeMedia()
        shadow.tracks.audio = active.tracks.audio
        registry = RenderRegistry()
        registry.register(active.capabilities, AsyncMock(side_effect=[active, active, shadow]))
        amber = ServerMediaRoutes(registry, {"studio-amber": "shape"})
        blue = ServerMediaRoutes(registry, {"studio-blue": "shape"})
        self.assertIs(await amber.open(request()), active)
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "already issued"):
                await blue.open(request("studio-blue"))
        active.stop.assert_not_called()
        active.release.assert_not_called()
        shadow.stop.assert_not_called()

    async def test_registry_does_not_keep_media_alive(self):
        async def allocate(_):
            return FakeMedia()
        host = routes(allocate)
        media = await host.open(request())
        refs = list(map(weakref.ref, (media, media.tracks.audio, media.tracks.video)))
        del media
        gc.collect()
        self.assertTrue(all(ref() is None for ref in refs))

    async def test_primary_offer_uses_host_route_and_tracks(self):
        factory = AsyncMock(return_value=FakeMedia())
        owner = mounted(factory)
        pc = NS(close=AsyncMock(), connectionState="closed", localDescription=NS(sdp="v=0"))
        with patch.object(gw.rtc_manager, "RTCPeerConnection", return_value=pc), \
             patch.object(gw, "negotiate_media", new_callable=AsyncMock) as negotiate:
            result = await owner.offer(dict(sdp="v=0", backend="forged", avatar="studio-blue"))
            self.assertEqual(result, dict(type="answer", sdp="v=0"))
        owner.gateway.renderer.presenter.assert_not_called()
        owner.gateway.renderer.options.assert_not_called()
        grant = factory.await_args.args[0]
        self.assertEqual((grant.avatar, grant.session), ("studio-amber", owner.id))
        self.assertIs(negotiate.await_args.args[1], factory.return_value.tracks)
        owner._schedule_playback = Mock()
        grant.notify({"generation": 1})
        await asyncio.sleep(0)
        owner._schedule_playback.assert_called_once()
        grant.notify({"generation": 1})
        owner.gateway.owner = None
        await asyncio.sleep(0)
        owner._schedule_playback.assert_called_once()
        await asyncio.gather(owner.close(), owner.close())
        pc.close.assert_awaited_once()
        owner.media.stop.assert_awaited_once()
        owner.media.release.assert_called_once()

    async def test_bad_binding_never_falls_back(self):
        owner = mounted(AsyncMock())
        owner.gateway.settings.value["avatar_id"] = "studio-blue"
        with self.assertRaises(web.HTTPBadRequest):
            await owner.offer({"sdp": "v=0"})
        self.assertTrue(owner.closed)
        self.assertIsNone(owner.media)
        owner.gateway.renderer.presenter.assert_not_called()

    async def test_revoked_during_open(self):
        for change in ("role", "owner", "routes"):
            media = FakeMedia()
            async def open_plugin(grant):
                if change == "role":
                    owner.gateway.settings.value["avatar_id"] = "studio-blue"
                elif change == "owner":
                    owner.gateway.owner = None
                else:
                    owner.gateway.media_routes = None
                return media
            owner = mounted(open_plugin)
            with self.assertRaises(web.HTTPConflict):
                await owner.offer({"sdp": "v=0"})
            self.assertIsNone(owner.media)
            self.assertIsNone(owner.pc)
            media.stop.assert_awaited_once()
            media.release.assert_called_once()

    async def test_late_allocation_cannot_block_close(self):
        entered, resume = asyncio.Event(), asyncio.Event()
        media = FakeMedia()
        async def stubborn(_):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await resume.wait()
                return media
        owner = mounted(stubborn)
        pending = asyncio.create_task(owner.offer({"sdp": "v=0"}))
        await asyncio.wait_for(entered.wait(), 1)
        try:
            await asyncio.wait_for(owner.close(), .7)
            with self.assertRaises(web.HTTPConflict):
                await asyncio.wait_for(pending, .3)
            media.release.assert_not_called()
            self.assertIsNone(owner.pc)
        finally:
            resume.set()
            await asyncio.wait_for(asyncio.gather(*owner.lifetime.late), .5)
        self.assertIsNone(owner.media)
        media.stop.assert_awaited_once()
        media.release.assert_called_once()
        self.assertEqual(owner.lifetime.counts["late_media_allocations"], 1)

    async def test_busy_attached_producer_does_not_lose_buffers(self):
        owner = mounted(AsyncMock())
        media = FakeMedia()
        media.stop.return_value = False
        owner.media = media
        owner.pc = NS(connectionState="closed", close=AsyncMock())
        with patch("rtc_transport.release_peer") as detach:
            await owner.close()
            detach.assert_called_once()
        owner.pc.close.assert_awaited_once()
        media.release.assert_not_called()
        self.assertEqual(owner.lifetime.counts["media_release_deferred"], 1)

    async def test_busy_unattached_producer_never_releases_early(self):
        owner = mounted(AsyncMock())
        media = FakeMedia()
        media.stop.return_value = False
        await owner.lifetime.discard_unattached(media)
        media.release.assert_not_called()
        self.assertEqual(owner.lifetime.counts["render_join_timeouts"], 1)
        await owner.close()

    async def test_cancellation_resistant_open_cannot_reclaim_owner(self):
        entered = asyncio.Event()
        media = FakeMedia()
        async def stubborn(_):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return media
        owner = mounted(stubborn)
        pending = asyncio.create_task(owner.offer({"sdp": "v=0"}))
        await asyncio.wait_for(entered.wait(), 1)
        await asyncio.wait_for(owner.close(), 2)
        with self.assertRaises(web.HTTPConflict):
            await pending
        self.assertIsNone(owner.media)
        self.assertIsNone(owner.pc)
        media.stop.assert_awaited_once()
        media.release.assert_called_once()



class OfferOverUdp(unittest.TestCase):
    def test_real_offer_and_cancel_over_loopback(self):
        from rtc_transport import run_media_loop
        run_media_loop(self.run_loopback())

    async def run_loopback(self):
        from aiortc import RTCPeerConnection, RTCConfiguration, RTCSessionDescription

        lab = Path(__file__).resolve().parents[1] / "avatar-lab" / "server_media_rehearsal.py"
        spec = importlib.util.spec_from_file_location("media_fixture", lab)
        fixture = importlib.util.module_from_spec(spec)
        with patch.object(sys, "path", list(sys.path)):
            spec.loader.exec_module(fixture)
        owner = mounted(AsyncMock())
        owner.gateway.media_routes = fixture.register()
        owner.video_preparation = None
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        receiver = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        received = {}
        receiver.on("track", lambda track: received.update({track.kind: track}))

        def block(phase):
            signal, grey = fixture.MARKERS["studio-amber"][phase]
            samples = 9000 * fixture.np.sin(2 * fixture.np.pi * signal * fixture.np.arange(320) / 16000)
            return owner.media.enqueue(samples, {"level": grey, "repeat": 500},
                                       generation=phase, start=True, end=True)

        async def read(phase):
            audio, video = await asyncio.gather(received["audio"].recv(), received["video"].recv())
            expected = fixture.MARKERS["studio-amber"][phase]
            return (abs(fixture.audio_frequency(audio) - expected[0]) <= 55 and
                    abs(fixture.video_level(video) - expected[1]) <= 9)

        async def exercise():
            for kind in ("audio", "video"):
                receiver.addTransceiver(kind, direction="recvonly")
            await receiver.setLocalDescription(await receiver.createOffer())
            reply = await owner.offer({"sdp": receiver.localDescription.sdp,
                                       "avatar_id": "studio-blue", "backend": "fixture-1"})
            self.assertIs(owner.pc, peer)
            self.assertEqual(owner.media.capabilities.backend, "fixture-0")
            self.assertTrue(block(0))
            await receiver.setRemoteDescription(RTCSessionDescription(**reply))
            self.assertTrue(await read(0))
            owner.media.cancel()
            self.assertFalse(block(0))
            self.assertTrue(block(1))
            for _ in range(24):
                if await read(1):
                    break
            else:
                self.fail("follow-up not received")
            for _ in range(5):
                self.assertTrue(await read(1))

        try:
            with patch("aioice.ice.get_host_addresses", return_value=["127.0.0.1"]), \
                 patch.object(gw.rtc_manager, "RTCPeerConnection", return_value=peer):
                await asyncio.wait_for(exercise(), 10)
        finally:
            await owner.close()
            await receiver.close()
            if owner.pc is None:
                await peer.close()
        self.assertFalse(owner.lifetime.counts["peer_close_timeouts"])
        self.assertFalse(owner.lifetime.counts["stop_listening_errors"])
        self.assertTrue(owner.media.stopped and owner.media.released)
        owner.gateway.renderer.presenter.assert_not_called()
        self.assertEqual(peer.connectionState, "closed")

if __name__ == "__main__":
    unittest.main()
