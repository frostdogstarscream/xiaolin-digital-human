import unittest
from rtc_repair_windows import join


class RepairWindows(unittest.TestCase):
    def setUp(self):
        self.run = dict(run="a", slot="N01", config="b4rtt", arm="B",
                        block="one", mode="calibrated", windows="2")
        self.w = dict(run="a", window=1, repair_meter=1, nack_requests=12, history_misses=1,
                      repair_first=6, repair_repeats=5, repair_candidates=2, repair_guard=1,
                      nack_rtt_skips=2, nack_coalesced=3, rtt_ms=320)

    def test_prior_rtt_cannot_cross_peers(self):
        w = self.w
        items = list(join([self.run, dict(self.run, run="b", windows="1")],
                          [w, dict(w, run="b", rtt_ms=70), dict(w, window=2, rtt_ms=91)]))
        self.assertEqual([None, None, 320], [r["prior_rtt_ms"] for r in items])

    def test_control_may_have_candidates_without_skipping(self):
        w = dict(self.w, repair_guard=0, nack_rtt_skips=None)
        self.assertEqual(1, len(list(join([dict(self.run, config="b4observe", windows=1)], [w]))))

    def test_unmeasured_failure_kept_but_partial_coverage_rejected(self):
        self.assertEqual([], list(join([dict(self.run, windows=0)], [])))
        with self.assertRaises(ValueError):
            list(join([self.run], [self.w]))

    def test_unusable_totals_or_order(self):
        for key, v in (("repair_meter", 0), ("window", 3), ("nack_requests", 13), ("repair_repeats", 4),
                       ("repair_guard", 0), ("history_misses", True), ("nack_rtt_skips", 1),
                       ("repair_candidates", 6), ("nack_coalesced", 1)):
            with self.assertRaises(ValueError, msg=key):
                list(join([self.run], [self.w, {**self.w, "window": 2, key: v}]))
