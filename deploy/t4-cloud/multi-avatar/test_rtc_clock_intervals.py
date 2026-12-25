from pathlib import Path
import unittest

from rtc_clock_intervals import interior, intervals, read_locked


def sample(ms, unit, *, lag=0, level=1):
    return (ms, unit, level, ms + lag)


def frame(t, n, clock=0, reason=""):
    return dict(display_target_ms=t, frame=n, video_unit=n + 5, reason=reason,
                clock_difference_ms=clock)


class IntervalTest(unittest.TestCase):
    def test_boundaries_are_excluded(self):
        audio = [sample(ms, n) for n, ms in enumerate([0, 20, 60, 100, 120, 140, 160, 240])]
        a, b = intervals([frame(0, 1), frame(120, 2, 95), frame(240, 5, 22)], audio)
        self.assertEqual((a["updates"], a["audio_span_ms"], a["delta_ms"]), (3, 40, 95))
        self.assertEqual((b["submissions"], b["updates"], b["delta_ms"]), (3, 2, -73))
        self.assertEqual((a["audio_state"], b["audio_state"]), ("progress", "few"))
        self.assertEqual(intervals([frame(0, 1), frame(119.99, 2)], audio), [])

    def test_no_claim_from_missing_endpoints(self):
        for error, result in [("no_bracket", "unbracketed"), ("wide_bracket", "unbracketed"),
                              ("no_video_source", "uncertain_video"), ("unmatched", "uncertain_video")]:
            only, = intervals([frame(0, 1, None, error), frame(200, 2)], [])
            self.assertIsNone(only["delta_ms"])
            self.assertEqual(only["endpoints"], result)
            self.assertEqual(only["max_time_gap_ms"], 200)
            self.assertIsNone(only["audio_span_ms"])
            self.assertIsNone(only["max_read_lag_ms"])

    def test_three_samples_are_not_sufficient(self):
        self.assertEqual(interior([sample(10, 1), sample(91, 2), sample(110, 3)], 0, 120)["audio_state"],
                         "time_gap")
        self.assertEqual(interior([sample(10, 1), sample(90, 6), sample(110, 7)], 0, 120)["audio_state"],
                         "unit_jump")
        self.assertEqual(interior([sample(10, 1), sample(90, 5), sample(110, 6, lag=81)], 0, 190)["audio_state"],
                         "late_read")
        good = interior([sample(10, 1), sample(90, 5, level=None), sample(110, 6, lag=80)], 0, 190)
        self.assertEqual((good["audio_state"], good["high"], good["missing_level"]), ("progress", 2, 1))

    def test_order_guard(self):
        for a, b in [(frame(30, 1), frame(20, 2)), (frame(30, 1), frame(150, 1))]:
            with self.assertRaises(ValueError):
                intervals([a, b], [])
        with self.assertRaises(ValueError):
            intervals([], [sample(20, 1), sample(20, 2)])
        with self.assertRaises(ValueError):
            interior([sample(10, 2), sample(60, 1)], 0, 120)

    def test_unknown_registration(self):
        with self.assertRaises(ValueError):
            read_locked(Path("."), Path(__file__))
