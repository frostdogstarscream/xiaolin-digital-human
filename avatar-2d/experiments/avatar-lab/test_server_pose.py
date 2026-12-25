import asyncio
import math
from unittest import IsolatedAsyncioTestCase

import numpy as np
from aiortc.mediastreams import MediaStreamError

from server_pose import SAMPLES, routes
from media_session import ServerRequest
from turn_manager import PlaybackClock


class Predictor:
    def __init__(self):
        self.saw = []
        self.block = asyncio.Event()
        self.block.set()

    async def predict(self, raw):
        self.saw.append(raw)
        await self.block.wait()
        return {"elapsed_ms": 1, "frames": [
            [0.] * 24 + [(i+1) / 10] + [0.] * 7
            for i in range(math.ceil(len(raw)*30/32000))]}


class SessionTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.worker = Predictor()
        self.host = routes(self.worker)
        self.notes = []
        self.media = await self.open("studio-amber", self.notes)

    async def open(self, role, notes):
        media = await self.host.open(ServerRequest(role, "fixture", notes.append))
        self.addAsyncCleanup(self.cleanup, media)
        return media

    async def cleanup(self, media):
        self.assertTrue(await media.stop())
        self.assertTrue(media.release())

    def offer(self, media=None, count=350, level=.25, key="one", start=True, end=True):
        media = media or self.media
        return media.enqueue(np.full(count, level, dtype=np.float32), {"id": key},
                             start=start, end=end, generation=media.generation)

    async def pair(self, media=None, video_first=False):
        media = media or self.media
        if video_first:
            b, a = await asyncio.gather(media.read("video"), media.read("audio"))
        else:
            a, b = await asyncio.gather(media.read("audio"), media.read("video"))
        self.assertEqual(a, b)
        return a

    async def test_tail_and_turn_manager(self):
        m = self.media
        self.assertTrue(self.offer(end=False, count=320))
        self.assertFalse(self.offer(start=False, key="other"))
        self.assertTrue(self.offer(start=False, count=30))
        self.assertFalse(self.offer(key="blocked"))
        await m._preparing
        self.assertEqual(m.queue_depth(), 2)
        self.assertFalse(self.offer(key="blocked"))
        packets = [await self.pair(), await self.pair(video_first=True)]
        self.assertEqual(self.worker.saw, [b"\0 " * 350])
        self.assertEqual(packets[0][1] + packets[1][1], b"\0 " * 350 + bytes(580))
        self.assertTrue(m.idle())
        self.assertEqual(m.stats["sent_samples"], 350)
        self.assertEqual([n["end"] for n in self.notes], [False, True])
        clock, job = PlaybackClock(), {}
        for event in self.notes:
            clock.advance(job, event, m.chunk)
        self.assertEqual(clock.frames, 2)
        self.assertTrue(clock.finished)
        self.assertEqual(job["exact_played_ms"], 350/16)

    async def test_shared_rational_clock(self):
        m = self.media
        self.assertTrue(self.offer(count=SAMPLES*6))
        await m._preparing
        ticks = [await self.pair(video_first=i%2) for i in range(6)]
        self.assertEqual([q[0] for q in ticks], list(range(6)))
        self.assertEqual([q[2][0] for q in ticks], [.1, .1, .2, .2, .3, .4])
        self.assertEqual((await self.pair())[2], (0., 0.))

    async def test_cancel_after_video_blocks_old_audio_preserves_ticks(self):
        m = self.media
        self.assertTrue(self.offer())
        await m._preparing
        self.assertEqual((await m.read("video"))[0], 0)
        m.cancel()
        self.assertTrue(self.offer(key="two", level=-.25, count=1))
        await m._preparing
        i, raw, _ = await m.read("audio")
        self.assertEqual((i, raw), (0, bytes(640)))
        self.assertEqual(self.notes, [])
        i, raw, _ = await self.pair()
        self.assertEqual((i, raw), (1, b"\0\xe0" + bytes(638)))
        self.assertEqual([(n["id"], n["generation"], n["end"]) for n in self.notes],
                         [("two", 2, True)])

    async def test_cancel_after_audio_neutralizes_old_pose(self):
        m = self.media
        self.assertTrue(self.offer())
        await m._preparing
        await m.read("audio")
        m.cancel()
        i, raw, pose = await m.read("video")
        self.assertEqual((i, raw, pose), (0, bytes(640), (0., 0.)))
        self.assertEqual(m.stats["sent_samples"], 320)
        self.assertFalse(any(n["end"] for n in self.notes))
        self.assertEqual((await self.pair())[0], 1)

    async def test_no_duplicate_read_and_stop_unblocks_reader(self):
        m = self.media
        await m.tracks.audio.recv()
        pending = asyncio.create_task(m.tracks.audio.recv())
        await asyncio.sleep(.01)
        self.assertFalse(pending.done())
        self.assertFalse(m.release())
        await m.stop()
        with self.assertRaises(MediaStreamError):
            await pending
        self.assertTrue(m.release())
        self.assertIsNone(m.notify)
        self.assertFalse(self.offer())

    async def test_outstanding_work_does_not_cross_roles(self):
        m = self.media
        other_notes = []
        other = await self.open("studio-blue", other_notes)
        self.assertNotEqual(m.owner, other.owner)
        self.worker.block.clear()
        self.assertTrue(self.offer())
        self.assertTrue(self.offer(other, count=3, level=-.25))
        await asyncio.sleep(.01)
        self.assertEqual(len(self.worker.saw), 2)
        m.cancel()
        self.assertTrue(self.offer(key="new", count=4, level=.5))
        self.worker.block.set()
        await asyncio.gather(m._preparing, other._preparing)
        q1, q2 = await asyncio.gather(self.pair(m), self.pair(other))
        self.assertEqual(q1[1][:10], b"\0@" * 4 + bytes(2))
        self.assertEqual(q2[1][:8], b"\0\xe0" * 3 + bytes(2))
        self.assertEqual([n["id"] for n in self.notes], ["new"])
        self.assertEqual([n["id"] for n in other_notes], ["one"])

    async def test_malformed_prediction_fails_closed(self):
        async def corrupt(_):
            return {"frames": [[float("nan")]*32], "elapsed_ms": 0}
        self.worker.predict = corrupt
        self.assertTrue(self.offer(count=1))
        await self.media._preparing
        self.assertEqual(self.media.error, "ValueError")
        self.assertFalse(self.offer())
        self.assertFalse(self.notes)
        with self.assertRaises(MediaStreamError):
            await self.media.read("video")

    async def test_unknown_owners_and_stale_epochs(self):
        with self.assertRaises(ValueError):
            await self.open("other", [])
        m = self.media
        for gen in (0, True, 2):
            self.assertFalse(m.enqueue([.1], {"id": "one"}, start=True, end=True, generation=gen))
        self.assertFalse(m.enqueue([.1], {"id": "one", "generation": 9},
                                   start=True, end=True, generation=1))
        self.assertFalse(m.request_motion("nod"))
        self.assertFalse(m.switch_assets("other", "other"))
        self.assertFalse(self.worker.saw)
        self.assertTrue(m.idle())

    async def test_missing_reader_stops_both_tracks(self):
        m = self.media
        m.reader_timeout = .03
        self.assertTrue(self.offer())
        await m._preparing
        await m.read("video")
        with self.assertRaises(MediaStreamError):
            await m.read("video")
        self.assertEqual(m.error, "unpaired_track")
        self.assertEqual(m.stats["faults"], 1)
        with self.assertRaises(MediaStreamError):
            await m.read("audio")
        self.assertEqual(self.notes, [])
        self.assertFalse(self.offer())
        self.assertFalse(m.idle())
        self.assertEqual(m.queue_depth(), 0)

    async def test_cancelled_before_start_does_not_rebind_job(self):
        m = self.media
        self.assertTrue(self.offer(count=1))
        m.cancel()
        self.assertTrue(self.offer(count=8, level=.125, key="two"))
        await m._preparing
        await self.pair()
        self.assertEqual(self.worker.saw, [b"\0\x10" * 8])
        self.assertEqual([n["id"] for n in self.notes], ["two"])

    async def test_failed_callback_invalidates_unpublished_packets(self):
        m = self.media
        def fail(_):
            raise RuntimeError("observer not available")
        m.notify = fail
        self.assertTrue(self.offer())
        await m._preparing
        with self.assertRaises(MediaStreamError):
            await m.read("audio")
        self.assertEqual(m.error, "notify")
        self.assertEqual(m.stats["faults"], 1)
        self.assertFalse(self.offer())
        self.assertFalse(self.notes)

    async def test_synthetic_transport_probe_can_distinguish_roles(self):
        from server_pose_rehearsal import alignment, diagnostic_pcm
        clip = np.frombuffer(diagnostic_pcm(), dtype="<i2")
        self.assertEqual(len(clip), 49172)
        source = np.r_[np.zeros(640), clip, np.zeros(640)]
        self.assertEqual(alignment(source, clip), (640, 1.))
        self.assertLess(alignment(source, clip[::-1])[1], .3)
