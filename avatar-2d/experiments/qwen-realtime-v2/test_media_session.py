"""Anonymized trace locked on ab0b4c7. Zero-valued input only."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import gateway50


async def playback_trace():
    log = []
    queue = asyncio.Queue()
    presenter = SimpleNamespace(generation=1, asr=SimpleNamespace(queue=queue))
    def enqueue(wave, event, *, start, end, generation):
        log.append(("pcm", len(wave), event["action"], start, end, generation))
        queue.put_nowait(None)
    def flush():
        log.append(("cancel", queue.qsize()))
        presenter.generation += 1
        while not queue.empty():
            queue.get_nowait()

    presenter.enqueue_stream = enqueue
    presenter.flush_talk = flush
    presenter.release_session_buffers = lambda: log.append(("buffers",))
    settings = SimpleNamespace(value=dict(lipsync_backend="wav2lip", avatar_id="studio-amber", wake_word="小琥"))
    ws = SimpleNamespace(closed=False, close=AsyncMock(), send_json=AsyncMock())
    app = SimpleNamespace(settings=settings, dlog=Mock(), fay_runner=None)
    s = gateway50.Session(app, ws, "visitor")
    app.owner = s
    s.p = presenter
    s.release_render = lambda: log.append(("release",))
    def job(number):
        return dict(generation=number, id=str(number), started=False,
                    turn=dict(gesture="nod", epoch=number, plan_id="demo"))

    first = job(1)
    s.enqueue(first, bytes(640))
    s.enqueue(first, bytes(320), end=True)
    log.append(("queued", s.voice_queue_depth()))
    s.clear_local()
    s.enqueue(first, bytes(64), end=True)
    s.enqueue(job(2), bytes(14), end=True)
    await asyncio.gather(s.close(), s.close())
    ws.close.assert_awaited_once()
    assert s.lifetime.counts == {"closed": 1}, s.lifetime.counts
    return log


class LegacyTrace(unittest.IsolatedAsyncioTestCase):
    async def test_adapter_owns_generation_and_buffers(self):
        from media_session import MediaSession
        from livetalking_media import LiveMedia
        presenter = SimpleNamespace(generation=8, enqueue_stream=Mock(),
                                    release_session_buffers=Mock(), request_motion=Mock(),
                                    asr=SimpleNamespace(queue=asyncio.Queue()))
        presenter.flush_talk = lambda: setattr(presenter, 'generation', 9)
        done = Mock()
        media = LiveMedia(presenter, done)
        self.assertIsInstance(media, MediaSession)
        self.assertTrue(media.idle())
        self.assertTrue(media.can_request_motion())
        media.request_motion("nod")
        presenter.request_motion.assert_called_once_with("nod")
        presenter.transitions = SimpleNamespace(phase="moving")
        self.assertFalse(media.can_request_motion())
        media.cancel()
        self.assertFalse(media.enqueue([], {}, start=True, end=True, generation=8))
        self.assertTrue(media.enqueue([], {}, start=True, end=True, generation=9))
        self.assertTrue(await media.stop())
        self.assertFalse(media.enqueue([], {}, start=True, end=True, generation=9))
        presenter.enqueue_stream.assert_called_once()
        self.assertTrue(media.release())
        self.assertTrue(media.release())
        presenter.release_session_buffers.assert_called_once()
        done.assert_called_once()

    async def test_failure_before_first_consumer_still_releases_lease(self):
        from livetalking_media import LiveMedia
        from unittest.mock import patch
        done = Mock()
        presenter = SimpleNamespace(release_session_buffers=Mock())
        renderer = SimpleNamespace(presenter=lambda *_: (presenter, done))
        with patch('livetalking_media.HumanPlayer', side_effect=ValueError):
            with self.assertRaises(ValueError):
                LiveMedia.open(renderer, object(), None, "studio-amber",
                               optimized=False, advance_idle=False)
        presenter.release_session_buffers.assert_called_once()
        done.assert_called_once()

    async def test_redacted_order_and_samples(self):
        self.assertEqual(await playback_trace(), [
            ("pcm", 320, "nod", True, False, 1),
            ("pcm", 160, "idle", False, True, 1),
            ("queued", 2), ("cancel", 2),
            ("pcm", 7, "nod", True, True, 2),
            ("cancel", 1), ("buffers",), ("release",)
        ])
