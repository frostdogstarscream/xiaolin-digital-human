import asyncio
import math
import unittest
from unittest.mock import AsyncMock

from local_media import Owner, PoseWorker, local_registry
from media_session import MediaSession
from pose_rehearsal import Scene, drain, exercise


class Predictor:
    async def predict(self, raw):
        self.input = raw
        return dict(frames=[[min(i/10, 1.)] * 32 for i in range(math.ceil(len(raw)*30/32000))],
                    elapsed_ms=1)


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.worker = Predictor()
        self.scene = Scene(local_registry(self.worker))
        self.media = await self.scene.connect()
        self.assertIsInstance(self.media, MediaSession)

    async def asyncTearDown(self):
        await self.scene.disconnect()

    async def test_rehearsal_no_presenter(self):
        result = await exercise(self.worker, bytes(32010))
        self.assertTrue(result["parent_independent"])
        self.assertEqual(result["replies"][0]["frames"], 31)
        self.assertEqual(result["history"].count("barge"), 1)
        self.assertEqual(result["history"].count("released"), 2)

    async def test_gates_and_session_ownership(self):
        self.assertFalse(self.scene.wake("other"))
        with self.assertRaises(RuntimeError):
            self.scene.question("a", bytes(14), "nod")
        self.assertTrue(self.scene.wake("琥珀"))
        self.assertFalse(self.scene.wake("琥珀"))
        with self.assertRaises(ValueError):
            self.scene.question("a", bytes(14), "unknown")
        raw = bytes.fromhex("0080ff7f0100ffff0000")
        result = await self.scene.question("a", raw, "nod")
        self.assertEqual(self.worker.input, raw)
        self.assertEqual(result["samples"], 5)
        self.assertEqual(self.media.queue_depth(), 1)
        other = Owner("studio-cyan", self.media.owner.session, 1)
        self.assertIsNone(self.media.take(other, self.media.generation))
        self.assertFalse(self.media.switch_assets(None, other.role))
        self.assertEqual(drain(self.media)[0].sample, 0)
        self.assertTrue(self.media.idle())
        self.assertFalse(self.media.release())

    async def test_late_first_prediction_cannot_overwrite_followup(self):
        started, finish = asyncio.Event(), asyncio.Event()
        async def delayed(raw):
            if len(raw) == 640:
                started.set()
                await finish.wait()
            return await Predictor().predict(raw)
        self.worker.predict = delayed
        self.scene.wake("琥珀")
        task = asyncio.create_task(self.scene.question("a", bytes(640), "nod"))
        await asyncio.wait_for(started.wait(), 1)
        await self.scene.question("b", bytes(641*2), "wave")
        finish.set()
        self.assertIsNone(await task)
        self.assertEqual(self.media.stats["dropped"], 1)
        self.assertEqual([frame.reply for frame in drain(self.media)], ["b", "b"])

    async def test_cancel_before_task_starts_and_reconnect(self):
        self.scene.wake("琥珀")
        old = self.scene.question("a", bytes(640), "nod")
        new = self.scene.question("a", bytes(640), "wave")
        self.assertIsNone(await old)
        await new
        self.assertEqual(drain(self.media)[0].action, "wave")
        await self.scene.connect()
        self.assertFalse(self.scene.awake)
        self.assertTrue(self.media.release())

    async def test_bad_sequence_and_nan_are_rejected(self):
        media = self.media
        meta = {"id": "a"}
        self.assertFalse(media.enqueue([0], meta, start=False, end=True, generation=1))
        self.assertFalse(media.enqueue([0], meta, start=True, end=True, generation=0))
        with self.assertRaises(ValueError):
            media.enqueue([float("nan")], meta, start=True, end=True, generation=1)
        self.assertTrue(media.enqueue([0], meta, start=True, end=False, generation=1))
        self.assertFalse(media.enqueue([0], {"id":"b"}, start=False, end=True, generation=1))
        self.assertTrue(media.enqueue([0], meta, start=False, end=True, generation=1))
        self.assertFalse(media.enqueue([0], meta, start=False, end=True, generation=1))
        self.worker.predict = AsyncMock(return_value=dict(frames=[[1]*31], elapsed_ms=2))
        with self.assertRaises(ValueError):
            await media.prepare()
        self.assertTrue(media.idle())
        self.assertIsNone(media.take(media.owner, 1))

    async def test_closed_and_excess_work_fail_early(self):
        worker = PoseWorker()
        with self.assertRaises(ValueError):
            await worker.predict(bytes(11))
        with self.assertRaises(ValueError):
            await worker.predict(bytes(960002))
        await worker.close()
        with self.assertRaises(RuntimeError):
            await worker.predict(bytes(2))

    async def test_close_during_inference(self):
        started = asyncio.Event()
        async def delayed(raw):
            started.set()
            await asyncio.Event().wait()
        self.worker.predict = delayed
        self.scene.wake("琥珀")
        task = asyncio.create_task(self.scene.question("x", bytes(3200), "wave"))
        await asyncio.wait_for(started.wait(), 1)
        await self.scene.disconnect()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(await self.media.stop())
        self.assertTrue(self.media.release())
        self.assertFalse(self.media.request_motion("nod"))
