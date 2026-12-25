"""Queue and single-reader ownership for the offline mono prediction worker."""
import asyncio
from types import SimpleNamespace
import unittest

from local_media import PoseWorker


class Pipe:
    def __init__(self):
        self.recorded = []
        self.closed = False
        self.results = asyncio.Queue()

    def write(self, data):
        if self.closed or int.from_bytes(data[:4], 'big') != (len(data)-4)//2:
            raise RuntimeError("Unexpected write")
        self.recorded.append(data[4:])

    async def drain(self):
        await asyncio.sleep(0)

    async def read(self, timeout):
        return await asyncio.wait_for(self.results.get(), 2)

    def complete(self, marker):
        self.results.put_nowait(dict(count=1, frames=[[marker]*32], independent=True))

    def close(self):
        self.closed = True


class QueuedWork(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pipe = Pipe()
        self.worker = PoseWorker()
        self.worker.process = SimpleNamespace(stdin=self.pipe, returncode=0)
        self.worker._read = self.pipe.read
        self.tasks = []

    async def asyncTearDown(self):
        for task in self.tasks:
            task.cancel()
        for _ in range(6):
            self.pipe.complete(9)
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.worker.close()
        self.assertFalse(self.worker.readers)
        self.assertFalse(self.worker.lock.locked())

    async def enqueue(self, digit):
        task = asyncio.create_task(self.worker.predict(bytes([digit, 0])))
        self.tasks.append(task)
        for _ in range(3):
            await asyncio.sleep(0)
        return task

    async def test_cancel_while_queued_prevents_write_and_keeps_order(self):
        active = await self.enqueue(1)
        old = await self.enqueue(2)
        latest = await self.enqueue(3)
        old.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await old
        self.pipe.complete(1)
        self.assertEqual((await active)['frames'][0][0], 1)
        for _ in range(4):
            await asyncio.sleep(0)
        self.assertEqual([x[0] for x in self.pipe.recorded], [1, 3])
        self.pipe.complete(3)
        self.assertEqual((await latest)['frames'][0][0], 3)
        self.assertEqual(self.worker.sent, 2)

    async def test_already_written_must_drain_even_when_the_caller_disappears(self):
        old = await self.enqueue(4)
        self.assertEqual(len(self.pipe.recorded), 1)
        old.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await old
        other = await self.enqueue(5)
        self.assertEqual(len(self.pipe.recorded), 1)
        self.pipe.complete(4)
        self.pipe.complete(5)
        self.assertEqual((await other)['frames'][0][0], 5)
        self.assertEqual([x[0] for x in self.pipe.recorded], [4, 5])

    async def test_cancel_queued_frees_one_of_the_four_slots_immediately(self):
        active = await self.enqueue(1)
        queued = [await self.enqueue(n) for n in (2, 3, 4)]
        with self.assertRaises(RuntimeError):
            await self.worker.predict(bytes(2))
        queued.pop(1).cancel()
        with self.assertRaises(asyncio.CancelledError):
            await self.tasks[2]
        self.assertEqual(len(self.worker.readers), 3)
        latest = await self.enqueue(5)
        self.assertEqual(len(self.worker.readers), 4)
        for n in (1, 2, 4, 5):
            self.pipe.complete(n)
        rows = await asyncio.gather(active, *queued, latest)
        self.assertEqual([r['frames'][0][0] for r in rows], [1, 2, 4, 5])
        self.assertEqual([x[0] for x in self.pipe.recorded], [1, 2, 4, 5])

    async def test_close_with_active_and_queued_drains_only_sent_request(self):
        first, waiting = await self.enqueue(1), await self.enqueue(2)
        closing = asyncio.create_task(self.worker.close())
        await asyncio.sleep(0)
        self.assertFalse(closing.done())
        self.pipe.complete(1)
        await closing
        self.assertEqual((await first)['frames'][0][0], 1)
        with self.assertRaises(RuntimeError):
            await waiting
        self.assertEqual(len(self.pipe.recorded), 1)
        self.assertFalse(self.worker.readers)

    async def test_corrupt_inflight_response_closes_before_next_writer(self):
        active, next_task = await self.enqueue(1), await self.enqueue(2)
        self.pipe.results.put_nowait(dict(count=2, frames=[], independent=True))
        with self.assertRaises(ValueError):
            await active
        with self.assertRaises(RuntimeError):
            await next_task
        self.assertEqual(len(self.pipe.recorded), 1)
        self.assertTrue(self.pipe.closed)

    async def test_cancelled_close_cannot_cancel_active_read(self):
        active = await self.enqueue(1)
        closing = asyncio.create_task(self.worker.close())
        await asyncio.sleep(0)
        closing.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await closing
        self.pipe.complete(1)
        self.assertEqual((await active)["frames"][0][0], 1)
        self.assertEqual(self.worker.sent, 1)
        await self.worker.close()
        self.assertTrue(self.worker.closed)

    async def test_many_interruptions_leave_only_the_active_reader(self):
        first = await self.enqueue(1)
        for n in range(2, 66):
            task = await self.enqueue(n)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(len(self.worker.readers), 1)
        last = await self.enqueue(66)
        self.pipe.complete(1)
        self.pipe.complete(66)
        self.assertEqual((await first)["frames"][0][0], 1)
        self.assertEqual((await last)["frames"][0][0], 66)
        self.assertEqual([x[0] for x in self.pipe.recorded], [1, 66])
