"""Fresh and stale receipt tests against two fictional server media adapters."""
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

import test_verified


class HandoffTests(IsolatedAsyncioTestCase):
    example = test_verified.Verified.example
    bound = test_verified.Verified.bound

    async def test_tracks_changed_during_listener_close_cannot_be_stopped(self):
        for which in ('audio', 'video', 'tracks', 'capabilities'):
            with self.subTest(which=which):
                s, other = self.bound(), self.bound()
                s.path_proof = NS(retired=AsyncMock(return_value=True))

                def swap():
                    if which in ('audio', 'video'):
                        setattr(s.media.tracks, which, getattr(other.media.tracks, which))
                    else:
                        setattr(s.media, which, getattr(other.media, which))

                s.stop_listening.side_effect = swap
                self.assertTrue(await s.release_standby())
                s.ws.close.assert_awaited_once_with(code=1000)
                s.media.stop.assert_not_called()
                s.media.release.assert_not_called()
                other.media.stop.assert_not_called()
                other.media.release.assert_not_called()
                other.pc.close.assert_not_called()

    async def test_track_change_while_stopping_blocks_release(self):
        s = self.bound()
        s.path_proof = NS(retired=AsyncMock(return_value=True))
        def swap():
            s.media.tracks.audio = object()
            return True
        s.media.stop.side_effect = swap
        self.assertTrue(await s.release_standby())
        s.ws.close.assert_awaited_once_with(code=1000)
        s.media.release.assert_not_called()
        self.assertFalse(s.lifetime.media_released)

    async def test_policy_change_after_cleanup_cannot_authorize_reconnect(self):
        s = self.bound()
        s.path_proof = NS(retired=AsyncMock(return_value=True))
        def swap():
            s.gateway.transport.verified_release = False
            return True
        s.media.release.side_effect = swap
        self.assertTrue(await s.release_standby())
        s.ws.close.assert_awaited_once_with(code=1000)

    async def test_concurrent_proofs_may_only_authorize_one_owner(self):
        import asyncio
        s = self.bound()
        async def proof():
            await asyncio.sleep(0)
            return True
        s.path_proof = NS(retired=proof)
        receipts = await asyncio.gather(*(s.release_standby() for _ in range(8)))
        self.assertEqual(sum(receipts), 1)
        s.media.stop.assert_awaited_once()
        s.media.release.assert_called_once()
        s.ws.close.assert_awaited_once_with(code=4012)

    async def test_audio_and_video_identity_outlive_a_new_pair_wrapper(self):
        s = self.bound()
        original = s.media

        class Server:
            capabilities = original.capabilities
            stop = original.stop
            release = original.release

            @property
            def tracks(self):
                return NS(audio=original.tracks.audio, video=original.tracks.video)

        s.media = Server()
        s.path_proof = NS(retired=AsyncMock(return_value=True))
        self.assertTrue(await s.release_standby())
        s.ws.close.assert_awaited_once_with(code=4012)
        original.stop.assert_awaited_once()
        original.release.assert_called_once()

    async def test_changed_legacy_track_does_not_mark_replacement_released(self):
        import test_standby_owner
        case = test_standby_owner.StandbyOwnerTests()
        s, other = case.example(), case.example()
        media, previous = s.media, s.p
        s.stop_listening.side_effect = lambda: case.swap(s, other, 'player')
        self.assertTrue(await s.release_standby())
        self.assertIs(s.media, media)
        self.assertFalse(media._stopping)
        self.assertFalse(media._released)
        previous.release_session_buffers.assert_called_once()
        other.release_render.assert_not_called()
        s.ws.close.assert_awaited_once_with(code=1000)
