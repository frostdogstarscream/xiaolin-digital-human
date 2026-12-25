"""Cross-branch tests. The only media used here are in-memory fictional adapters."""
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

from aiohttp import web
import gateway50 as gw
import rtc_path_proof
import test_receipt
import test_server_media_routes as foreign


class Verified(unittest.IsolatedAsyncioTestCase):
    example = test_receipt.Handoff.example

    def bound(self):
        s = self.example()
        s.gateway.transport = NS(trial="b3", slice_tcp=True, relay_recovery=True,
                                 stats_timeout=False, bundle_host="192.0.2.5",
                                 standby_release=True, verified_release=True)
        s.acceptance = True
        return s

    async def test_foreign_server_can_prove_only_while_both_tracks_are_valid(self):
        s = self.bound()
        with tempfile.TemporaryDirectory() as location:
            root = Path(location)
            (root / ".validating").touch()
            proof = rtc_path_proof.bind(s, "https://127.0.0.1:6445", root=root)
            self.assertIsNotNone(proof)
            self.assertTrue(proof.ready())
            s.media.tracks.video = None
            self.assertFalse(proof.ready())
        await s.close()

    async def test_recheck_identity_after_retiring_probe(self):
        for mode in ("peer", "media", "audio", "video", "role", "revision", "origin", "host", "socket"):
            with self.subTest(mode=mode):
                s = self.bound()
                other = self.example()
                async def change():
                    if mode == "peer":
                        s.pc = other.pc
                    elif mode == "media":
                        s.media = other.media
                    elif mode in ("audio", "video"):
                        setattr(s.media.tracks, mode, object())
                    elif mode == "role":
                        s.gateway.settings.value["avatar_id"] = "mock-amber"
                    elif mode == "revision":
                        s.gateway.settings.value["revision"] = 1
                    elif mode == "socket":
                        s.ws = other.ws
                    elif mode == "origin":
                        s.ws.closed = True
                    else:
                        s.gateway.media_routes = object()
                    return True
                s.path_proof = NS(retired=change)
                self.assertFalse(await s.release_standby())
                s.ws.close.assert_not_called()
                self.assertFalse(s.closed)
                await s.close()

    async def test_invalid_media_does_not_consume_a_proof(self):
        s = self.bound()
        s.media.tracks.video = s.media.tracks.audio
        s.path_proof = NS(retired=AsyncMock(return_value=True))
        self.assertFalse(await s.release_standby())
        s.path_proof.retired.assert_not_awaited()
        await s.close()

    async def test_verified_adapter_stops_exactly_once(self):
        s = self.bound()
        s.path_proof = NS(retired=AsyncMock(return_value=True))
        self.assertTrue(await s.release_standby())
        s.media.stop.assert_awaited_once()
        s.media.release.assert_called_once()
        s.ws.close.assert_awaited_once_with(code=4012)

    async def test_stop_must_never_release_a_replacement(self):
        s = self.bound()
        s.path_proof = NS(retired=AsyncMock(return_value=True))
        original, replacement = s.media, self.example().media
        async def changed():
            s.media = replacement
            return True
        original.stop.side_effect = changed
        self.assertTrue(await s.release_standby())
        replacement.release.assert_not_called()
        replacement.stop.assert_not_called()
        original.release.assert_called_once()
        s.ws.close.assert_awaited_once_with(code=1000)

    async def test_late_binding_rejected_before_foreign_route(self):
        s = self.bound()
        host = object.__new__(gw.Gateway)
        host.settings_lock = s.lock
        host.media_routes = foreign.routes(AsyncMock())
        host.settings = NS(value={"avatar_id": "studio-amber", "lipsync_backend": "shape", "revision": 2})
        host.owner = s
        for binding, error in [((s, "studio-amber", 1), web.HTTPConflict),
                               ((s, "studio-amber", 2), ValueError)]:
            with self.assertRaises(error):
                await host._apply_settings_locked({"avatar_id": "studio-blue"}, binding=binding)
        await s.close()

    async def test_late_swap_before_receipt_cannot_confirm_or_close_replacement(self):
        for mode in ("peer", "role", "revision", "host", "proof", "socket"):
            with self.subTest(mode=mode):
                s = self.bound()
                s.path_proof = NS(retired=AsyncMock(return_value=True))
                peer, socket = s.pc, s.ws
                other = self.example()

                async def closed():
                    peer.connectionState = "closed"

                async def swap():
                    if mode == "peer":
                        s.pc = other.pc
                    elif mode == "role":
                        s.gateway.settings.value["avatar_id"] = "studio-blue"
                    elif mode == "revision":
                        s.gateway.settings.value["revision"] = 2
                    elif mode == "proof":
                        s.path_proof = object()
                    elif mode == "socket":
                        s.ws = other.ws
                    else:
                        s.gateway.media_routes = object()
                    return True

                peer.close.side_effect = closed
                s.media.stop.side_effect = swap
                self.assertTrue(await s.release_standby())
                peer.close.assert_awaited_once()
                other.pc.close.assert_not_called()
                other.ws.close.assert_not_called()
                socket.close.assert_awaited_once_with(code=1000)
                s.media.release.assert_called_once()

    async def test_a_truthy_non_boolean_proof_cannot_grant_a_receipt(self):
        s = self.bound()
        s.path_proof = NS(retired=AsyncMock(return_value=1))
        self.assertFalse(await s.release_standby())
        s.ws.close.assert_not_called()
        await s.close()
