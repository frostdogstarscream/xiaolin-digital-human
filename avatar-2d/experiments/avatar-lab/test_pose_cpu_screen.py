"""CPU experiment controls, using no vendor model or external connection."""
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from local_media import PoseWorker
from pose_cpu_screen import screen, windows
from test_pose_context_screen import estimate


class FakeWorker:
    def __init__(self):
        self.closed = False
        self.process = SimpleNamespace(returncode=None)
        self.readers = set()
        self.sent = 0
        self.info = dict(loaded_ms=123)

    async def predict(self, pcm):
        self.sent += 1
        return estimate(len(pcm)//2)

    async def close(self):
        self.closed = True
        self.process.returncode = 0


class CpuTests(IsolatedAsyncioTestCase):
    clips = [b'ab'*53000, b'cd'*49172]

    async def test_invalid_thread_count_never_launches(self):
        with patch('asyncio.create_subprocess_exec', new_callable=AsyncMock) as launch:
            for bad in (True, None, 4., '2', -1, 1, 3, 8):
                with self.assertRaises(ValueError):
                    await PoseWorker.start(Path.cwd(), cpu_threads=bad)
            launch.assert_not_called()

    async def test_confirm_effective_value_and_clean_up_mismatch(self):
        with patch('asyncio.create_subprocess_exec', new_callable=AsyncMock) as launch, \
             patch.object(PoseWorker, '_read', new_callable=AsyncMock) as read, \
             patch.object(PoseWorker, 'close', new_callable=AsyncMock) as cleanup:
            read.return_value = dict(ready=True, device="CPUExecutionProvider", fps=30, threads=2)
            await PoseWorker.start(Path.cwd())
            self.assertEqual(launch.call_args.args[-1], "2")
            with self.assertRaises(RuntimeError):
                await PoseWorker.start(Path.cwd(), cpu_threads=4)
            self.assertEqual(launch.call_args.args[-1], "4")
            cleanup.assert_awaited_once()

    async def test_windows_preserve_prefix_and_reverse_inputs(self):
        parts = list(windows(self.clips, reverse=True))
        self.assertEqual([len(pcm)//2 for _, _, pcm in parts],
                         [38400, 44800, 49172, 38400, 44800, 53000])
        for index, _, part in parts:
            self.assertTrue(self.clips[index].startswith(part))
        with self.assertRaises(ValueError):
            await screen(None, [b'xy'*44800])

    async def test_no_overlap_and_complete_blocks(self):
        workers = []
        async def allocate(root, cpu_threads):
            self.assertTrue(all(w.closed for _, w in workers))
            worker = FakeWorker()
            workers.append((cpu_threads, worker))
            return worker

        rows = await screen(None, self.clips, allocate=allocate)
        self.assertEqual([n for n, _ in workers], [2, 4, 4, 2]*2)
        self.assertTrue(all(w.sent == 7 and w.closed for _, w in workers))
        self.assertEqual(len(rows), 48)
        self.assertTrue(all(r['mouth_mae'] == r['smile_mae'] == 0. for r in rows))

    async def test_close_on_failed_prediction(self):
        worker = FakeWorker()
        worker.predict = AsyncMock(side_effect=ValueError('incomplete'))
        with self.assertRaises(ValueError):
            await screen(None, self.clips, allocate=AsyncMock(return_value=worker))
        self.assertTrue(worker.closed)
