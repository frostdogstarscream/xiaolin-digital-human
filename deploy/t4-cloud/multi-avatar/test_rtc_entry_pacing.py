import unittest

import rtc_entry_pacing as pace


class OfflineInputTiming(unittest.TestCase):
    def test_segmenter_has_two_distinct_clips_and_preserves_signs(self):
        for ms in pace.PERIODS:
            baseline = pace.segment(ms, pace.timing(ms, 0, 100))
            self.assertEqual(len(baseline), 2)
            self.assertIn(pace.struct.pack('<h', 6700)*1600, baseline[0][1])
            self.assertIn(pace.struct.pack('<h', -6700)*1600, baseline[0][1])
            self.assertIn(pace.struct.pack('<h', 5300)*1600, baseline[1][1])
            self.assertNotIn(pace.struct.pack('<h', 5300)*1600, baseline[0][1])

    def test_all_grant_times_through_bound_keep_order_length_and_spacing(self):
        for ms in pace.PERIODS:
            for period in (100, 90, 80):
                for evidence in range(401):
                    emitted = pace.timing(ms, evidence, period)
                    self.assertEqual(len(emitted)*ms, pace.DURATION)
                    self.assertTrue(all(capture == (n+1)*ms and t >= max(capture, evidence)
                                        for n, capture, t in emitted))
                    self.assertTrue(all(b[2]-a[2] >= ms*period//100 for a, b in zip(emitted, emitted[1:])))
                result = pace.replay(ms, 400, period)
                self.assertEqual(result['exact_clips'], 1)
                self.assertLessEqual(result['max_queued_ms'], 400)

    def test_closed_before_release_during_drain_and_after_catchup(self):
        for ms in pace.PERIODS:
            self.assertEqual(pace.timing(ms, 401, 80), [])
            self.assertEqual(pace.timing(ms, 330, 90, revoke=330), [])
            for stop in (331, 450, 1125, 2450):
                records = pace.timing(ms, 330, 80, revoke=stop)
                self.assertTrue(records)
                self.assertTrue(all(t<stop for _, _, t in records))
                self.assertEqual(records, pace.timing(ms, 330, 80)[:len(records)])

    def test_steady_cost_and_minimum_step(self):
        for ms in pace.PERIODS:
            row = pace.replay(ms, 350, 100)
            self.assertEqual(row['first_clip_lag_ms'], 350-ms)
            self.assertEqual(row['second_clip_lag_ms'], 350-ms)
            self.assertIsNone(row['caught_up_ms'])
            fast = pace.replay(ms, 350, 80)
            self.assertEqual(fast['min_spacing_ms'], ms*4//5)
            self.assertEqual(fast['second_clip_lag_ms'], 0)

    def test_invalid_controls_and_missing_or_duplicated_packets_are_rejected(self):
        for args in [(30, 350, 100), (20, True, 90), (40, 0, 75), (20, -1, 100)]:
            with self.assertRaises(ValueError):
                pace.timing(*args)
        for records in [[(1, 20, 20)], [(0, 20, 20)]*2, [(0, 25, 20)], [(False, 20, 20)]]:
            with self.assertRaises(ValueError):
                pace.segment(20, records)
