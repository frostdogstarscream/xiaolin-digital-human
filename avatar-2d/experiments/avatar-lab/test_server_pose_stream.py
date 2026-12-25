import asyncio
import math
from unittest import IsolatedAsyncioTestCase

import numpy as np
from aiortc.mediastreams import MediaStreamError

from server_pose_stream import BLOCK, LEFT, RIGHT, FOLLOWING, LIMIT, SAMPLES, STREAM, stream_routes
from local_media import MAX_SAMPLES
from media_session import ServerRequest


class TestWorker:
    def __init__(self):
        self.buffers = []
        self.block = asyncio.Event()
        self.block.set()

    async def predict(self, raw):
        self.buffers.append(raw)
        await self.block.wait()
        poses = [[0.] * 24 + [i / 200.] + [0.] * 7 for i in range(math.ceil(len(raw)*30/32000))]
        return {"frames": poses, "elapsed_ms": 1}


class StreamingSessionTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.worker = TestWorker()
        self.host = stream_routes(self.worker)
        self.notes = []
        self.media = await self.open("studio-amber", self.notes)

    async def open(self, role, log):
        m = await self.host.open(ServerRequest(role, "same", log.append))
        self.addAsyncCleanup(self.cleanup, m)
        self.assertEqual(m.capabilities, STREAM)
        return m

    async def cleanup(self, m):
        self.assertTrue(await m.stop())
        self.assertTrue(m.release())

    def offer(self, values, start=False, end=False, media=None, name="one", generation=None):
        m = media or self.media
        gen = m.generation if generation is None else generation
        return m.enqueue(values, {"id": name, "generation": gen},
                         start=start, end=end, generation=gen)

    async def tick(self, m=None, reverse=False):
        m = m or self.media
        m._next = None  # no real-time delay in the deterministic sample checks
        a, b = ("video", "audio") if reverse else ("audio", "video")
        sample = await m.read(a)
        self.assertEqual(sample, await m.read(b))
        await asyncio.sleep(0)
        return sample

    async def test_incremental_input_starts_before_end_then_emits_exact_tail_once(self):
        m = self.media
        data = (np.arange(3*BLOCK + 87, dtype=np.float32) % 60000 - 30000) / 32768
        self.assertTrue(self.offer(data[:BLOCK+RIGHT-1], start=True))
        self.assertIsNone(m._preparing)
        self.assertEqual((await self.tick())[1], bytes(2*SAMPLES))
        self.assertTrue(self.offer(data[BLOCK+RIGHT-1:BLOCK+RIGHT]))
        await m._preparing
        self.assertFalse(m.idle())
        self.assertEqual(len(self.worker.buffers), 1)
        packets = [(await self.tick())[1]]
        self.assertEqual(self.notes[-1]["status"], "start")
        self.assertFalse(self.notes[-1]["end"])
        self.assertEqual(m.stats["early_starts"], 1)
        self.assertTrue(self.offer(data[BLOCK+RIGHT:], end=True))
        self.assertFalse(self.offer(data[:1], start=True))
        await m._preparing
        count = math.ceil(len(data)/SAMPLES)
        for i in range(1, count):
            packets.append((await self.tick(reverse=i%2))[1])
        wanted = (data*32768).astype("<i2").tobytes()
        self.assertEqual(b"".join(packets), wanted.ljust(count*2*SAMPLES, b"\0"))
        self.assertEqual([n["played_ms"] for n in self.notes],
                         [min((i+1)*SAMPLES, len(data))/16 for i in range(count)])
        self.assertEqual([n["end"] for n in self.notes], [False]*(count-1)+[True])
        self.assertEqual(m.stats["sent_samples"], len(data))
        self.assertEqual(m.stats["starved_ticks"], 0)
        self.assertEqual(m.stats["committed"], 1)
        self.assertEqual(m.queue_depth(), 0)
        self.assertTrue(m.idle())
        self.assertTrue(self.offer(data[:1], start=True, end=True))
        await m._preparing
        await self.tick()
        self.assertTrue(self.notes[-1]["end"])
        self.assertEqual(self.notes[-1]["played_ms"], 1/16)

    async def test_coefficient_clock_uses_only_the_center_of_overlapping_windows(self):
        m = self.media
        data = (np.arange(6*BLOCK, dtype=np.float32)%60000-30000)/32768
        raw = (data*32768).astype("<i2").tobytes()
        self.assertTrue(self.offer(data, start=True, end=True))
        await m._preparing
        self.assertEqual(len(self.worker.buffers), 2)
        self.assertLessEqual(m.stats["peak_ahead"], LIMIT)
        for n in range(len(data)//SAMPLES):
            i = n*SAMPLES
            block = i//BLOCK * BLOCK
            lo = max(0, block-LEFT)
            _, _, pose = await self.tick()
            self.assertAlmostEqual(pose[0], ((i-lo)*30//16000) / 200)
        self.assertEqual(len(self.worker.buffers), 6)
        for j, request in enumerate(self.worker.buffers):
            lo = max(j*BLOCK - LEFT, 0)
            lookahead = FOLLOWING if j else RIGHT
            self.assertEqual(request, raw[2*lo:2*((j+1)*BLOCK + lookahead)])
        self.assertEqual(m.stats["video_frames"], 6*BLOCK*30//16000)
        self.assertLessEqual(m.stats["peak_ahead"], LIMIT)

    async def test_underflow_does_not_advance_a_reply_or_finish_it(self):
        m = self.media
        self.assertTrue(self.offer(np.ones(BLOCK+RIGHT), start=True))
        await m._preparing
        for _ in range(BLOCK//SAMPLES):
            await self.tick()
        self.assertEqual((await self.tick())[1:], (bytes(2*SAMPLES), (0., 0.)))
        self.assertEqual(m.stats["starved_ticks"], 1)
        self.assertEqual(m.stats["sent_samples"], BLOCK)
        self.assertFalse(self.notes[-1]["end"])
        self.assertEqual(m.queue_depth(), RIGHT//SAMPLES)
        self.assertTrue(self.offer([], end=True))
        await m._preparing
        for _ in range(RIGHT//SAMPLES):
            await self.tick()
        self.assertTrue(self.notes[-1]["end"])
        self.assertEqual(m.stats["sent_samples"], BLOCK+RIGHT)

    async def test_stale_worker_ignoring_cancellation_cannot_replace_a_new_generation(self):
        m = self.media
        release = asyncio.Event()
        entered = asyncio.Event()
        saved = self.worker.predict
        async def late(raw):
            if not entered.is_set():
                entered.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    await release.wait()
                return {"frames": [[float("nan")]*32]}
            return await saved(raw)
        self.worker.predict = late
        self.assertTrue(self.offer(np.ones(BLOCK+RIGHT), start=True))
        old = m._preparing
        await entered.wait()
        m.cancel()
        try:
            self.assertFalse(self.offer([.2], start=True, end=True, generation=1))
            self.assertTrue(self.offer([-.5], start=True, end=True))
            await m._preparing
        finally:
            release.set()
        await old
        self.assertEqual((await self.tick())[1][:2], b"\0\xc0")
        self.assertEqual([n["generation"] for n in self.notes], [2])
        self.assertIsNone(m.error)
        self.assertEqual(m.stats["dropped"], 1)

    async def test_cancel_mid_pair_and_immediate_reuse_same_id(self):
        m = self.media
        self.assertTrue(self.offer(np.ones(BLOCK+RIGHT), start=True))
        await m._preparing
        video = await m.read("video")
        m.cancel()
        self.assertTrue(self.offer([.25], start=True, end=True))
        await m._preparing
        audio = await m.read("audio")
        self.assertEqual(audio[0], video[0])
        self.assertEqual(audio[1], bytes(2*SAMPLES))
        self.assertEqual(self.notes, [])
        self.assertEqual((await self.tick())[1][:2], b"\0\x20")
        self.assertEqual(m.stats["sent_samples"], 1)

    async def test_same_ids_on_distinct_sessions_never_mix_pcm_or_callbacks(self):
        notes = []
        other = await self.open("studio-blue", notes)
        self.worker.block.clear()
        self.assertTrue(self.offer(np.full(BLOCK+RIGHT,.25), start=True))
        self.assertTrue(self.offer(np.full(BLOCK+RIGHT,-.25), start=True, media=other))
        await asyncio.sleep(0)
        self.media.cancel()
        self.worker.block.set()
        await other._preparing
        self.assertEqual((await self.tick())[1], bytes(2*SAMPLES))
        self.assertEqual((await self.tick(other))[1], b"\0\xe0"*SAMPLES)
        self.assertEqual(self.notes, [])
        self.assertEqual(notes[0]["generation"], 1)
        self.assertFalse(self.offer([.1], name="else", media=other, end=True))

    async def test_invalid_worker_tail_fails_closed_and_no_false_end(self):
        m = self.media
        self.assertTrue(self.offer(np.ones(BLOCK+RIGHT), start=True))
        await m._preparing
        await self.tick()
        async def wrong(raw):
            return {"frames": [[float("nan")]*32] * (RIGHT*30//16000)}
        self.worker.predict = wrong
        self.assertTrue(self.offer([.25], end=True))
        await m._preparing
        self.assertEqual(m.error, "ValueError")
        self.assertEqual(m.queue_depth(), 0)
        self.assertTrue(all(not w["end"] for w in self.notes))
        with self.assertRaises(MediaStreamError):
            await m.read("audio")
        self.assertFalse(self.offer([0], start=True, end=True))

    async def test_bounded_input_and_invalid_generation_do_not_modify_the_reply(self):
        m = self.media
        with self.assertRaises(BufferError):
            self.offer(np.zeros(MAX_SAMPLES+1), start=True, end=True)
        self.assertTrue(m.idle())
        self.assertFalse(self.offer([.2], generation=True, start=True))
        self.assertFalse(m.enqueue([.2], {"id":"x","generation":True}, start=True, end=True, generation=1))
        self.assertTrue(self.offer([.25], start=True))
        self.assertFalse(self.offer([.1], name="else"))
        self.assertFalse(self.offer([.1], start=True))
        with self.assertRaises(RuntimeError):
            m.prepare()
        self.assertEqual(m.queue_depth(), 1)
        with self.assertRaises(ValueError):
            self.offer([math.inf], end=True)
        self.assertTrue(self.offer([], end=True))
        await m._preparing
        self.assertEqual((await self.tick())[1][:2], b"\0\x20")
        self.assertEqual(m.stats["sent_samples"], 1)

    async def test_shutdown_while_the_worker_is_waiting(self):
        m = self.media
        self.worker.block.clear()
        self.offer(np.zeros(BLOCK+RIGHT), start=True)
        await asyncio.sleep(0)
        self.assertFalse(m.release())
        self.assertTrue(await m.stop())
        self.assertTrue(m.release())
        self.assertFalse(self.offer([.1], start=True))
        self.assertFalse(m._jobs)
        self.assertEqual(self.notes, [])

    async def test_same_length_tail_cache_never_survives_reply_or_interruption(self):
        m = self.media
        for level in (.5, -.25, .25):
            self.assertTrue(self.offer(np.full(BLOCK+RIGHT, level), start=True))
            await m._preparing
            self.assertTrue(self.offer([], end=True))
            await m._preparing
            self.assertEqual(self.worker.buffers[-1], np.full(BLOCK+RIGHT, level*32768, "<i2").tobytes())
            if level < 0:
                m.cancel()
            else:
                for _ in range((BLOCK+RIGHT)//SAMPLES):
                    await self.tick()
            self.assertIsNone(m._last_window)
            self.assertTrue(m.idle())
        self.assertEqual(len(self.worker.buffers), 3)
        self.assertEqual(m.stats["reused"], 3)
        self.assertEqual(sum(e["end"] for e in self.notes), 2)

    async def test_following_prediction_has_compute_headroom_and_does_not_read_future_pcm(self):
        m = self.media
        self.assertGreater(RIGHT, FOLLOWING)
        self.assertTrue(self.offer(np.zeros(BLOCK+RIGHT), start=True))
        await m._preparing
        n = BLOCK+FOLLOWING-RIGHT
        self.assertTrue(self.offer(np.zeros(n-1)))
        self.assertIsNone(m._preparing)
        self.assertTrue(self.offer([.25]))
        await m._preparing
        self.assertEqual(m._prepared, 2*BLOCK)
        self.assertEqual(len(self.worker.buffers[-1]), 2*(2*BLOCK+FOLLOWING))
        self.assertEqual(self.worker.buffers[-1][-2:], b"\x00\x20")
        self.assertEqual(m.stats["sent_samples"], 0)
        self.assertEqual(m.stats["committed"], 0)
        self.assertEqual(m.stats["peak_ahead"], LIMIT)
        self.assertFalse(m.idle())

    async def test_cancellation_during_the_second_prediction_discards_the_unplayed_prefix(self):
        m = self.media
        self.assertTrue(self.offer(np.zeros(BLOCK+RIGHT), start=True))
        await m._preparing
        await self.tick()
        self.worker.block.clear()
        self.assertTrue(self.offer(np.ones(BLOCK+FOLLOWING-RIGHT)))
        await asyncio.sleep(0)
        self.assertIsNotNone(m._preparing)
        old = m.generation
        m.cancel()
        self.worker.block.set()
        self.assertFalse(self.offer([.5], end=True, generation=old))
        self.assertTrue(self.offer([.25], start=True, end=True))
        await m._preparing
        self.assertEqual((await self.tick())[1], b"\x00\x20"+bytes(2*SAMPLES-2))
        self.assertEqual([(x["generation"], x["end"]) for x in self.notes], [(old, False), (old+1, True)])
        self.assertEqual(m.stats["sent_samples"], SAMPLES+1)
        self.assertEqual(m.stats["committed"], 1)
