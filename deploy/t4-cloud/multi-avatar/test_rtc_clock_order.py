import unittest

import rtc_media_clock as original
from rtc_clock_order import inspect_audio

ORIGIN = (1 << 24) - 960
PHASE = {"audio": ORIGIN}


def point(n, time, lag=0):
    return [(ORIGIN + 960*n) & original.MASK, time, time+lag, 1]


class AudioOrderTest(unittest.TestCase):
    def test_phase_wrap_skip_and_equal_read_are_valid(self):
        self.assertEqual(inspect_audio([point(0, 1, 10), point(2, 11)], PHASE, 3), [])

    def test_equal_times_keep_original_rejection(self):
        raw = [point(0, 0), point(1, 20, 1), point(2, 20, 9), point(3, 30)]
        snapshot = [q[:] for q in raw]
        with self.assertRaisesRegex(ValueError, "audio_order"):
            original.clean_audio(raw, PHASE)
        item, = inspect_audio(raw, PHASE, 4)
        self.assertEqual(item, dict(right_index=2, reason="source_tie", units=1,
                                    read_step_ms=8, source_step_ms=0, prior_ms=20, next_ms=10))
        self.assertEqual(raw, snapshot)
        with self.assertRaisesRegex(ValueError, "audio_order"):
            original.clean_audio(raw, PHASE)

    def test_first_and_last_ties_and_no_smoothing(self):
        a, b = inspect_audio([point(j, 5, j) for j in range(3)], PHASE, 3)
        self.assertIsNone(a["prior_ms"])
        self.assertIsNone(b["next_ms"])
        self.assertEqual((a["next_ms"], b["prior_ms"]), (0, 0))

    def test_multiple_causes_preserved(self):
        raw = [point(2, 50), point(2, 60), point(0, 40)]
        a, b = inspect_audio(raw, PHASE, 3)
        self.assertEqual(a["reason"], "unit_repeat")
        self.assertEqual(b["reason"], "unit_reverse+source_reverse+read_reverse")

    def test_read_reversal_alone(self):
        event, = inspect_audio([point(0, 50, 40), point(1, 70)], PHASE, 2)
        self.assertEqual(event["reason"], "read_reverse")

    def test_malformed_sample_after_tie_never_included(self):
        for bad in (None, point(2, 30, 1000), point(104, 40), [1, 30, 30, 1],
                    point(2, float("nan")), [False, 4, 4, 1], point(2, 10)[:3]):
            with self.subTest(sample=bad), self.assertRaises(ValueError):
                inspect_audio([point(0, 0), point(1, 0), bad], PHASE, 4)

    def test_limits(self):
        for raw, limit in (([], 2), ([point(0, 1)], True),
                           ([point(0, 1)] * (original.LIMIT+1), 2)):
            with self.assertRaises(ValueError):
                inspect_audio(raw, PHASE, limit)


if __name__ == "__main__":
    unittest.main()
