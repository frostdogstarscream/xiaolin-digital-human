"""Synthetic plug-in faults must not turn unaccepted audio into played samples."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from test_server_media_routes import FakeMedia, mounted


class MediaAckTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.media = FakeMedia()
        self.factory = AsyncMock(return_value=self.media)
        self.owner = mounted(self.factory)
        await self.owner._attach_registered_media(self.owner.gateway.media_routes, "studio-amber")
        self.grant = self.factory.await_args.args[0]
        self.owner._schedule_playback = Mock()
        self.owner.actions = Mock()
        self.owner.actions.context.return_value = {}
        turn = dict(epoch=1, plan_id="plan", gesture="idle")
        self.job = dict(id="reply", generation=self.media.generation, turn=turn,
                        started=False, pending=b"x" * 200, audio_bytes=200)

    async def test_delayed_callback_from_detached_instance(self):
        self.grant.notify(dict(id="reply", generation=self.media.generation))
        self.owner.media = FakeMedia()
        await asyncio.sleep(0)
        self.owner._schedule_playback.assert_not_called()

    async def test_event_does_not_alias_mutated_backend_state(self):
        notice = dict(id="reply", generation=self.media.generation, status="start")
        self.grant.notify(notice)
        notice.update(id="other", status="end")
        await asyncio.sleep(0)
        self.owner._schedule_playback.assert_called_once_with(
            dict(id="reply", generation=self.media.generation, status="start"))

    async def test_rejected_last_block_is_not_completed(self):
        self.media.enqueue.return_value = False
        with self.assertRaises(RuntimeError):
            self.owner.finish_audio(self.job)
        self.assertFalse(self.job.get("audio_done"))
        self.assertFalse(self.job["started"])
        self.assertFalse(self.job.get("queued_samples"))
        self.assertFalse(self.job.get("enqueued_ms"))
        self.assertNotIn("first_enqueue_at", self.job)

    async def test_second_refusal_does_not_credit_unaccepted_samples(self):
        self.media.enqueue.side_effect = [True, False]
        self.owner.enqueue(self.job, bytes(640))
        with self.assertRaises(RuntimeError):
            self.owner.finish_audio(self.job)
        self.assertEqual(self.job["queued_samples"], 320)
        self.assertEqual(self.job["enqueued_ms"], 20)
        self.assertFalse(self.job.get("audio_done"))

    async def test_only_explicit_acceptance_is_success(self):
        self.media.enqueue.return_value = 1
        with self.assertRaises(RuntimeError):
            self.owner.enqueue(self.job, bytes(40))
        self.assertFalse(self.job["started"])

    async def test_stop_filler_on_first_rejection(self):
        self.media.enqueue.return_value = False
        with self.assertRaises(RuntimeError):
            self.owner._enqueue_filler_pcm(bytes(6500))
        self.assertEqual(self.media.enqueue.call_count, 1)

    async def test_unchanged_start_and_end_on_success(self):
        self.media.enqueue.return_value = True
        self.owner.enqueue(self.job, bytes(640))
        self.owner.finish_audio(self.job)
        self.assertEqual(self.job["queued_samples"], 420)
        self.assertEqual(self.job["enqueued_ms"], 26.25)
        self.assertTrue(self.job["started"] and self.job["audio_done"])
        self.assertEqual([(item.kwargs["start"], item.kwargs["end"])
                          for item in self.media.enqueue.call_args_list], [(True, False), (False, True)])

    async def test_cancelled_job_never_touches_plugin(self):
        self.job["cancelled"] = True
        self.owner.enqueue(self.job, bytes(640))
        self.media.enqueue.assert_not_called()

    async def test_changed_generation_does_not_imply_audio_done(self):
        self.job["generation"] += 1
        self.owner.finish_audio(self.job)
        self.media.enqueue.assert_not_called()
        self.assertFalse(self.job.get("audio_done"))
        self.assertTrue(self.job["cancelled"])

    async def test_plugin_exception_drops_pending_data_and_does_not_expose_details(self):
        self.media.enqueue.side_effect = ValueError("backend-private-details")
        with self.assertRaisesRegex(RuntimeError, "^Registered renderer did not accept audio$"):
            self.owner.finish_audio(self.job)
        self.media.cancel.assert_called_once_with()
        self.assertTrue(self.job["cancelled"])
        self.assertEqual(self.job["pending"], b"")
        self.assertFalse(self.job.get("audio_done"))

    async def test_prior_failure_never_cancels_other_owner(self):
        other = FakeMedia()

        def changed(*args, **kwargs):
            self.owner.media = other
            return False

        self.media.enqueue.side_effect = changed
        with self.assertRaises(RuntimeError):
            self.owner.finish_audio(self.job)
        other.enqueue.assert_not_called()
        other.cancel.assert_not_called()

    async def test_coroutine_is_not_accepted_as_an_acknowledgement(self):
        self.media.enqueue = AsyncMock(return_value=True)
        with self.assertRaises(RuntimeError):
            self.owner.finish_audio(self.job)
        self.media.enqueue.assert_not_awaited()
        self.media.cancel.assert_called_once_with()

    async def test_failed_cancel_never_reports_success_or_exposes_plugin_text(self):
        self.media.enqueue.return_value = False
        self.media.cancel.side_effect = RuntimeError("private cleanup details")
        with self.assertRaisesRegex(RuntimeError, "^Registered renderer did not accept audio$"):
            self.owner.finish_audio(self.job)
        self.assertEqual(self.owner.lifetime.counts["renderer_cancel_errors"], 1)
        self.assertTrue(self.job["cancelled"])
        self.assertNotIn("first_enqueue_at", self.job)

    async def test_generation_change_during_submission_never_cancels_new_reply(self):
        def changed(*args, **kwargs):
            self.media.generation += 1
            return True

        self.media.enqueue.side_effect = changed
        with self.assertRaises(RuntimeError):
            self.owner.finish_audio(self.job)
        self.media.cancel.assert_not_called()
        self.assertFalse(self.job.get("audio_done"))

    async def test_legacy_media_callback_does_not_require_new_return_value(self):
        self.owner.gateway.media_routes = None
        self.media.enqueue.return_value = None
        self.owner.finish_audio(self.job)
        self.assertTrue(self.job.get("audio_done"))
        self.assertEqual(self.job["queued_samples"], 100)
        self.media.cancel.assert_not_called()
