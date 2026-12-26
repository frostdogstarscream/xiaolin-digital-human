"""Keep ONNX and PyTorch experiments independent of each other and of live avatars."""
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from lite_pose_worker import limit_ort
from local_media import PoseWorker
from pose_cpu_screen import screen
from test_pose_cpu_screen import FakeWorker


class OrtTests(IsolatedAsyncioTestCase):
    clips = [b'ab' * 49172, b'cd' * 53000]

    async def test_experiments_cannot_be_combined(self):
        with patch('asyncio.create_subprocess_exec', new_callable=AsyncMock) as launch:
            for threads, flag in ((4, True), (2, 1), (2, '4'), (4, None)):
                with self.assertRaises(ValueError):
                    await PoseWorker.start(Path.cwd(), cpu_threads=threads, limit_ort=flag)
            launch.assert_not_called()

    async def test_child_must_acknowledge_the_pool(self):
        with patch('asyncio.create_subprocess_exec', new_callable=AsyncMock) as launch, \
             patch.object(PoseWorker, '_read', new_callable=AsyncMock) as read, \
             patch.object(PoseWorker, 'close', new_callable=AsyncMock) as cleanup:
            read.return_value = dict(ready=True, device='CPUExecutionProvider', fps=30, threads=2)
            with self.assertRaises(RuntimeError):
                await PoseWorker.start(Path.cwd(), limit_ort=True)
            cleanup.assert_awaited_once()
            read.return_value.update(ort_threads=4)
            await PoseWorker.start(Path.cwd(), limit_ort=True)
            self.assertEqual(launch.call_args.args[-2:], ('2', 'ort4'))

    def test_replacement_checks_io_and_device(self):
        def session(threads=0, provider='CPUExecutionProvider', width=32):
            return SimpleNamespace(
                get_providers=lambda: [provider],
                get_session_options=lambda: SimpleNamespace(intra_op_num_threads=threads),
                get_inputs=lambda: [SimpleNamespace(name='a', type='float', shape=[1, 40])],
                get_outputs=lambda: [SimpleNamespace(name='b', type='float', shape=[1, width])])
        factory = Mock()
        module = SimpleNamespace(SessionOptions=SimpleNamespace, InferenceSession=factory)
        with patch.dict('sys.modules', onnxruntime=module):
            for wrong in (session(4, width=8), session(4, 'CUDAExecutionProvider'), session(2)):
                model = SimpleNamespace(audio2mouth_model=session())
                factory.return_value = wrong
                with self.assertRaises(ValueError):
                    limit_ort(model, Path('.'))
                self.assertIsNone(model.audio2mouth_model)
            model = SimpleNamespace(audio2mouth_model=session())
            factory.return_value = session(4)
            limit_ort(model, Path('.'))
            self.assertIs(model.audio2mouth_model, factory.return_value)
            opts = factory.call_args.kwargs
            self.assertEqual(opts['providers'], ['CPUExecutionProvider'])
            self.assertEqual(opts['sess_options'].intra_op_num_threads, 4)

    async def test_process_totals_and_arm_do_not_depend_on_torch(self):
        workers = []

        async def allocate(root, *, cpu_threads, limit_ort):
            self.assertEqual(cpu_threads, 2)
            w = FakeWorker()
            w.info.update(threads=2, ort_threads=4 if limit_ort else 0)
            workers.append(w)
            return w

        rows = await screen(None, self.clips, allocate=allocate, compare_ort=True,
                            snapshot=lambda w: (w.sent/2, 100+w.sent))
        self.assertEqual([w.info['ort_threads'] for w in workers], [0, 4, 4, 0]*2)
        self.assertTrue(all(w.closed for w in workers))
        self.assertEqual([r['arm'] for r in rows[::6]], list('ABBAABBA'))
        self.assertEqual(len(rows), 48)
        self.assertTrue(all(r['threads'] == 2 and r['trial_cpu_ms'] == 3500
                            and r['peak_bytes'] == 107 and
                            r['ort_threads'] == (4 if r['arm'] == 'B' else 0) for r in rows))

    async def test_bad_handshake_and_bad_counters_fail_closed(self):
        for pool, readings in ((4, []), (False, []), (0, [(1, 10), (.5, 20)]),
                               (0, [(0, 100), (float("nan"), 200)])):
            w = FakeWorker()
            w.info.update(threads=2, ort_threads=pool)
            with self.assertRaises(ValueError):
                await screen(None, self.clips, allocate=AsyncMock(return_value=w),
                             compare_ort=True, snapshot=Mock(side_effect=readings))
            self.assertTrue(w.closed)
