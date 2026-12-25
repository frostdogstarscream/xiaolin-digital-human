import unittest

from rtc_marker_intervals import MASK, intervals, match, parse


def phases(n=130):
    return [(MASK - 100 + 1800 * i) & MASK for i in range(n)]


def channels(n=130):
    rows = [
        [0, t, 1000 + 20000 * i, 2000 + 20000 * i, 3000 + 20000 * i, 0, 0, 0, (i + 1) * 1200]
        for i, t in enumerate(phases(n))
    ]
    return dict(
        inbound=n * 1200,
        readout=n * 1200,
        stops=0,
        missing=0,
        markers=dict(version=1, pending=0, overflow=0, rows=rows),
    )


def frames(n=130):
    return [[i + 1, 400 + 20 * i, 290 + 20 * i, 1, 401 + 20 * i] for i in range(n)]


class Markers(unittest.TestCase):
    def test_identity_and_wrap(self):
        streams = parse(channels())
        ticks = phases()
        stream = match(ticks, streams)
        n, rows = intervals(frames(), ticks, stream)
        self.assertEqual(n, 130)
        self.assertEqual(len(rows), 129)
        self.assertTrue(all(r["status"] == "measured" for r in rows))

    def test_segment_identity(self):
        data = channels()
        samples = frames()
        for r in data["markers"]["rows"][50:]:
            r[2] += 150000
            r[3] += 250000
            r[4] += 270000
            r[5] = 1
        data["stops"] = 1
        for frame in samples[50:]:
            frame[2] += 280
            frame[1] += 350
        _, rows = intervals(samples, phases(), parse(data)[0])
        r = rows[49]
        self.assertEqual(r["large"], 1)
        self.assertEqual(r["pauses"], 1)
        self.assertEqual(r["read_ms"], 270)
        self.assertEqual(r["present_ms"], 370)
        self.assertEqual(
            [r[k + "_delta_ms"] for k in ("queue", "shaping", "post_write", "post_receive")],
            [100, 20, 10, 70],
        )
        self.assertEqual(r["arrival_ms"] + sum(v for k, v in r.items() if k.endswith("_delta_ms")), 370)

    def test_missing_and_duplicate_markers(self):
        data = channels()
        data["markers"]["rows"][5][1] = phases()[6]
        n, rows = intervals(frames(), phases(), parse(data)[0])
        self.assertEqual(n, 128)
        self.assertEqual([r["status"] for r in rows[4:7]], ["missing"] * 3)
        self.assertEqual(rows[7]["status"], "measured")
        self.assertNotIn("arrival_ms", rows[4])

    def test_missing_callback_is_not_single_frame(self):
        samples = frames()
        samples.pop(5)
        ticks = phases()
        ticks.pop(5)
        _, rows = intervals(samples, ticks, parse(channels())[0])
        self.assertEqual(rows[4]["status"], "skipped_callback")
        self.assertNotIn("receive_ms", rows[4])

    def test_sequence_gap_and_source_jump(self):
        data = channels()
        data["missing"] = 2
        for r in data["markers"]["rows"][15:]:
            r[6] = 2
        ticks = phases()
        ticks.pop(4)
        samples = frames(len(ticks))
        _, rows = intervals(samples, ticks, parse(data)[0])
        self.assertEqual(rows[3]["status"], "source_jump")
        self.assertEqual(rows[13]["status"], "sequence_change")

    def test_fail_closed(self):
        for idx, v in (
            (0, 17),
            (1, MASK + 1),
            (2, True),
            (3, -1),
            (3, None),
            (4, 6000),
            (5, 2),
            (6, 2),
            (7, -1),
            (8, 1),
        ):
            data = channels()
            data["markers"]["rows"][3][idx] = v
            with self.assertRaises(ValueError):
                parse(data)
        for key in ("version", "pending", "overflow"):
            data = channels()
            data["markers"][key] = 2
            with self.assertRaises(ValueError):
                parse(data)

    def test_ambiguous_stream_or_duplicated_phase(self):
        stream = parse(channels())[0]
        with self.assertRaises(ValueError):
            match(phases(), {1: stream, 2: stream})
        with self.assertRaises(ValueError):
            intervals(frames(), [0] * 130, stream)
        with self.assertRaises(ValueError):
            intervals(frames(), phases(129), stream)

    def test_censored_after_shutdown(self):
        data = channels()
        data["markers"]["rows"][-1][3:5] = [None, None]
        data["markers"]["pending"] = 1
        with self.assertRaises(ValueError):
            parse(data)
        data["readout"] -= 1
        self.assertEqual(len(parse(data)[0]), 129)
