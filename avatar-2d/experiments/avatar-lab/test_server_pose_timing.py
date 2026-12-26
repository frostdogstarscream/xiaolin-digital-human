import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from server_pose_timing import SerialQueue, WindowTimes, compare_pair, fixtures, threads_for


class Timings(IsolatedAsyncioTestCase):
    def test_groups(self):
        self.assertEqual([threads_for(n) for n in range(8)], [2, 4, 4, 2, 4, 2, 2, 4])
        for bad in (-1, 8, False, None, 1., "0"):
            with self.assertRaises(ValueError):
                threads_for(bad)

    async def test_two_roles_record_different_waits(self):
        gate = asyncio.Event()
        entered = asyncio.Event()
        seen = []

        class Fake:
            reference = {}

            async def predict(self, raw):
                seen.append(raw)
                entered.set()
                await gate.wait()
                return dict(elapsed_ms=0., label=raw)

        queue = SerialQueue(Fake())
        first, second = WindowTimes(queue), WindowTimes(queue)
        a = asyncio.create_task(first.predict(b'ab'))
        await entered.wait()
        b = asyncio.create_task(second.predict(b'cdef'))
        await asyncio.sleep(.02)
        self.assertEqual(seen, [b'ab'])
        gate.set()
        left, right = await asyncio.gather(a, b)
        self.assertEqual((left['label'], right['label']), (b'ab', b'cdef'))
        self.assertEqual(first.entries[0][2], 1)
        self.assertEqual(second.entries[0][2], 2)
        self.assertGreater(second.entries[0][3]['queue_ms'], 1)

    async def test_bad_worker_duration_and_release(self):
        fake = AsyncMock()
        queue = SerialQueue(fake)
        for value in (True, None, '1', -1, float('nan'), float('inf'), 5000):
            fake.predict.return_value = dict(elapsed_ms=value)
            with self.assertRaises(ValueError):
                await queue.predict(b'ab')
        self.assertFalse(queue.lock.locked())

    async def test_prefix_not_mixed_with_reply(self):
        fake = AsyncMock()
        fake.predict.return_value = dict(elapsed_ms=0.)
        queue = SerialQueue(fake)
        await queue.predict(b'old')
        meter = WindowTimes(queue)
        await meter.predict(b'next')
        self.assertEqual([n for _, _, n, _ in meter.entries], [2])

    async def test_clips_and_arms_have_separate_baselines(self):
        from hashlib import sha256
        clips = fixtures()

        class Fake:
            reference = {}

            async def predict(self, raw):
                self.reference[sha256(raw).digest()] = [len(raw)]
                return dict(elapsed_ms=0.)

        predictor = Fake()
        with patch('server_pose_timing.compare', new_callable=AsyncMock) as compare:
            compare.return_value = [{}]
            data = await compare_pair(predictor, 1)
            self.assertEqual(data, [dict(trial=1, threads=4, arm='B')])
            queue = compare.call_args.args[0]
            self.assertEqual(len(queue.baselines), 2)
            self.assertEqual(compare.call_args.kwargs['offset'], 2)
            for clip in clips:
                predictor.reference[sha256(clip).digest()][0] = 0
                self.assertEqual(queue.baselines[sha256(clip).digest()], [len(clip)])
            with self.assertRaises(ValueError):
                await compare_pair(predictor, 1, (clips[0][:64000], clips[1][:64000]))

    def test_settings_change_only_one_pool(self):
        from server_pose_timing import settings
        trials = [settings(i, True) for i in range(8)]
        self.assertEqual([s['threads'] for s in trials], [2]*8)
        self.assertEqual([s['ort_threads'] for s in trials], [0, 4, 4, 0, 4, 0, 0, 4])
        self.assertEqual([s['arm'] for s in trials], list('ABBABAAB'))
        self.assertEqual(settings(1, False), dict(trial=1, threads=4, arm='B'))
        with self.assertRaises(ValueError):
            settings(0, 1)

    async def test_replay_profile_and_cleanup(self):
        from types import SimpleNamespace
        from server_pose_timing import measure, settings
        for effective, response, ok in [(4, True, True), (0, True, False), (4, False, False)]:
            worker = SimpleNamespace(closed=True, readers=set(), sent=16, close=AsyncMock(),
                                     process=SimpleNamespace(returncode=0),
                                     info=dict(ort_threads=effective, threads=2, loaded_ms=4))
            rows = [settings(1, response)] * 4
            with patch('server_pose_timing.PoseWorker.start', new_callable=AsyncMock) as acquire, \
                 patch('server_pose_timing.resources', side_effect=[(1, 100), (2, 110)]):
                acquire.return_value = worker
                replay = AsyncMock(return_value=rows)
                if ok:
                    trials = await measure(None, 1, replay=replay, compare_ort=True)
                    self.assertEqual((trials['threads'], trials['ort_threads']), (2, 4))
                    self.assertEqual(trials['cpu_ms'], 1000)
                else:
                    with self.assertRaises((ValueError, RuntimeError, KeyError)):
                        await measure(None, 1, replay=replay, compare_ort=True)
                acquire.assert_awaited_once_with(None, cpu_threads=2, limit_ort=True)
                worker.close.assert_awaited_once()
