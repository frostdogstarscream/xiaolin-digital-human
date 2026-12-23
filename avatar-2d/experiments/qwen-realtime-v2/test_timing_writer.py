"""Media observations must stay small and have no effect on the active turn."""
import asyncio
import gc
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from performance_monitor import PerformanceMonitor
import reply_trace as traces


class TimingWriterTests(unittest.IsolatedAsyncioTestCase):
    async def test_ordered_and_bounded_even_when_one_write_fails(self):
        writer = traces.TimingWriter(capacity=2)
        with patch.object(traces, "_write", side_effect=[OSError("full"), None, None]) as write:
            with self.assertLogs("qwen", level="WARNING"):
                self.assertTrue(writer.submit(Path("a"), {"i": 1}))
                self.assertTrue(writer.submit(Path("a"), {"i": 2}))
                self.assertFalse(writer.submit(Path("a"), {"i": 3}))
                await writer.drain()
            self.assertTrue(writer.submit(Path("a"), {"i": 4}))
            await writer.drain()
            self.assertEqual(writer.status(), dict(pending=0, errors=1, rejected=1))
            self.assertEqual([c.args[1]["i"] for c in write.call_args_list], [1, 2, 4])

    async def test_media_and_playback_use_only_validation_directory_and_runtime_release(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, MULTI_AVATAR_RELEASE_ID="abc123"):
            mon = PerformanceMonitor(root)
            probe = mon.start(validation=True)
            self.addCleanup(mon.close)
            self.assertIn(probe._gc, gc.callbacks)
            self.assertIs(probe, mon.start(validation=True))
            probe.pushed(2)
            probe.pushed(2.25)
            mon.observe(dict(window_ms=980, framesDecoded=48, presented_fps=47,
                             text="private", release_id="forged", push_gap_ms=666),
                        dict(id="t1", text="private"), True)
            traces.write_playback(root, {"id": "bad id", "audio_bytes": 6000}, "t1", True)
            await traces.drain()
            self.assertFalse((Path(root)/"timing").exists())
            for filename in ("media.jsonl", "playback-metrics.jsonl"):
                raw = (Path(root)/"validation-timing"/filename).read_text()
                self.assertNotIn("private", raw)
                row = json.loads(raw)
                self.assertEqual(row["release_id"], "abc123")
                self.assertTrue(row["validation"])
                self.assertEqual(row["turn_id"], "t1")
            self.assertIsNone(row["id"])
            self.assertEqual(mon.windows[-1]["push_gap_ms"], 250)
            self.assertEqual(mon.windows[-1]["pushed_frames"], 2)
            self.assertEqual(probe.snapshot()["push_gap_ms"], 0)
            timer = probe.timer
            mon.close()
            mon.close()
            self.assertNotIn(probe._gc, gc.callbacks)
            self.assertTrue(timer.cancelled())

    async def test_writer_stop_does_not_cancel_started_write(self):
        writer = traces.TimingWriter(3)
        ready = asyncio.Event()
        finish = asyncio.Event()

        async def slow(*args):
            ready.set()
            await finish.wait()

        with patch.object(asyncio, "to_thread", side_effect=slow):
            writer.submit(Path("a"), {})
            await asyncio.wait_for(ready.wait(), 1)
            waiter = asyncio.create_task(writer.drain())
            await asyncio.sleep(0)
            waiter.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await waiter
            self.assertFalse(writer.task.cancelled())
            finish.set()
            await asyncio.wait_for(writer.drain(), 1)
