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
    async def test_redacted_order_and_samples(self):
        self.assertEqual(await playback_trace(), [
            ("pcm", 320, "nod", True, False, 1),
            ("pcm", 160, "idle", False, True, 1),
            ("queued", 2), ("cancel", 2),
            ("pcm", 7, "nod", True, True, 2),
            ("cancel", 1), ("buffers",), ("release",)
        ])
