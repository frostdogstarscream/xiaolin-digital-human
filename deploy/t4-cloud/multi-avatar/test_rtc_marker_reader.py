import asyncio
import random
import struct
import unittest

from rtc_marker_reader import MarkerHeaders, MarkerReader, MarkerConnector
from rtc_trial_sequences import TurnFrames


def body(n=1, *, tick=0xA0FFFFFF, tag=3, ext=b"x", end=True, pt=100):
    data = struct.pack("!BBHII", 128, pt + (128 if end else 0), n, tick, tag) + ext
    return struct.pack("!HH", 0x4001, len(data)) + data + b"\0" * (-len(data) % 4)


class TestMarkers(unittest.TestCase):
    def test_slice_parity_short_padding_and_wrap(self):
        stream = (
            bytes(20)
            + body(65534, end=False)
            + body(65535, ext=b"")
            + body(0, ext=b"abc")
            + body(4, tick=2, tag=8)
            + body(2, tick=1)
            + body(1)
            + body(pt=72)
            + b"@\1\0\0"
        )
        base = TurnFrames()
        base.feed(stream)
        for step in (1, 2, 3, 4, 7, 15, 16, 17, 512):
            reader = MarkerHeaders()
            for i in range(0, len(stream), step):
                reader.feed(stream[i : i + step])
            self.assertEqual(reader.offset, len(stream))
            self.assertEqual(len(reader.rows), 5)
            self.assertEqual(reader.rows[0][1], 0xFFFFFF)
            self.assertEqual(reader.rows[0][8], 20 + len(body()) + len(body(ext=b"")))
            self.assertEqual(reader.rows[2][0:2], [1, 2])
            self.assertEqual(reader.rows[-1][6:8], [1, 1])
            self.assertEqual(reader.skipped, 3)
            self.assertEqual(reader.max_retain, 16)
            self.assertFalse(reader.buffer)
            self.assertEqual(
                [vars(x) for x in reader.streams.values()], [vars(x) for x in base.streams.values()]
            )

    def test_never_retain_body(self):
        reader = MarkerHeaders()
        raw = body(ext=b"private" * 8000)
        reader.feed(raw[:-1])
        self.assertEqual(len(reader.buffer), 16)
        self.assertNotIn(b"private", reader.buffer)
        self.assertEqual(reader.rows, [])
        reader.feed(raw[-1:])
        self.assertEqual(len(reader.rows), 1)
        self.assertEqual(reader.max_retain, 16)

    def test_deterministic_fragmentation(self):
        rng = random.Random(84)
        raw = b"".join(
            body(
                j,
                tag=rng.randrange(8),
                ext=b"x" * rng.randrange(1333),
                pt=rng.choice((71, 72, 96, 109)),
                end=bool(rng.randrange(2)),
            )
            for j in range(970)
        )
        tracker, reference = MarkerHeaders(), TurnFrames()
        i = 0
        while i < len(raw):
            n = rng.randrange(1, 5000)
            tracker.feed(raw[i : i + n])
            reference.feed(raw[i : i + n])
            i += n
        self.assertEqual(
            [vars(c) for c in reference.streams.values()], [vars(c) for c in tracker.streams.values()]
        )
        self.assertEqual(tracker.skipped, reference.other)
        self.assertLessEqual(tracker.max_retain, 16)

    def test_bound_and_bad_channel(self):
        reader = MarkerHeaders()
        reader.LIMIT = 2
        reader.feed(body() * 5)
        self.assertEqual((len(reader.rows), reader.overflow), (2, 3))
        with self.assertRaises(ValueError):
            reader.feed(bytes((0xC0, 0, 0, 0)))
        reader = MarkerHeaders()
        with self.assertRaises(ValueError):
            for tag in range(17):
                reader.feed(body(tag=tag))

    def test_partial_flow_and_read_boundaries(self):
        tracker = MarkerHeaders()
        tracker.feed(body() + body() + body())
        tracker.submitted(len(body()) - 1, 10, 20)
        self.assertIsNone(tracker.rows[0][4])
        tracker.submitted(2 * len(body()), 30, 32)
        self.assertEqual(tracker.rows[0][3:5], [30, 32])
        self.assertEqual(tracker.rows[1][3:5], [30, 32])
        self.assertIsNone(tracker.rows[2][3])


class TestReader(unittest.IsolatedAsyncioTestCase):
    async def test_pacing(self):
        now = [9.0]
        r = MarkerReader(clock=lambda: now[0])
        now[0] += 0.015
        r.feed_data(body() + body(2))
        now[0] += 0.03
        await r.read(len(body()))
        r.local_write(now[0] + 0.002)
        stats = r.report()
        self.assertEqual(stats["markers"]["rows"][0][2:5], [15000, 45000, 47000])
        self.assertEqual(stats["markers"]["pending"], 1)
        self.assertEqual(stats["limit"], 65536)
        self.assertNotIn("ids", str(stats))
        self.assertNotIn("private", str(stats))

    async def test_pause_evidence(self):
        class Transport:
            def pause_reading(self):
                pass

            def resume_reading(self):
                pass

        reader = MarkerReader()
        reader.set_transport(Transport())
        reader.feed_data(body(ext=b"x" * 1000) * 140)
        self.assertTrue(reader._paused)
        await reader.read(120000)
        reader.local_write(reader.clock())
        self.assertFalse(reader._paused)
        self.assertEqual(reader.report()["markers"]["rows"][0][5], 1)

    async def test_invalid_report_kept_separate(self):
        reader = MarkerReader()
        reader.feed_data(b"\x80\0\0\0")
        self.assertTrue(reader.report()["invalid"])

    async def test_not_active_by_default(self):
        connector = MarkerConnector()
        with self.assertRaises(ValueError):
            await connector(None, None)
        for flag in (True, -1, "1", None, 2):
            with self.assertRaises(ValueError):
                connector.select(flag)
