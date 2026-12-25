import unittest

from rtc_pressure_onset import audit, sample


def packet():
    reader = dict(limit=65536, high=150000, inbound=160000, readout=110000,
                  stops=1, stopped_ms=200, longest_ms=200, pending=0,
                  first_gap_ms=301, missing=3, invalid=0, overflow=0, points=[
                      [100, 150000, 0, 150000, 1, 1, 110, 0, 0],
                      [300, 150000, 110000, 40000, 0, 1, 110, 0, 0],
                      [301, 160000, 110000, 50000, 0, 1, 115, 3, 0]])
    run = dict(slot="H00", run="id-calibrated_rate", arm="B", mode="calibrated_rate",
               tcp_reason="consistent", reader_verified="0", status="late", wake_status="late")
    data = dict(key="id", mode="calibrated_rate", variant="b4slice", parallel=False,
                marker_flag=1, marker_reader=[reader], wires=[{"read": 110000}],
                streams=[[{"missing": 2}]], stats=dict(media=[
                    dict(time_ms=1300, nack_requests=0, history_misses=0),
                    dict(time_ms=2300, nack_requests=5, history_misses=4)]),
                attributed_tcp=[dict(ms=1000, flow=1), dict(ms=1200, flow=1, rwnd_limited=25)])
    return run, data


class PressureHistoryTests(unittest.TestCase):
    def setUp(self):
        self.run_row, self.datum = packet()
        self.tcp = self.datum["attributed_tcp"]
        self.media = self.datum["stats"]["media"]
        self.reader = self.datum["marker_reader"][0]

    def record(self):
        return sample(self.datum, self.run_row, "H")

    def test_read_order_and_independent_clocks(self):
        row = self.record()
        self.assertEqual((row["gap_position"], row["prior_pauses"], row["since_resume_ms"]),
                         ("after_resume_100ms", 1, 1))
        self.assertEqual(row["reported_order"], "by_previous_window")
        self.assertEqual((row["limit_sample_ms"], row["previous_end_ms"], row["feedback_end_ms"]),
                         (200, 300, 1300))
        for item in self.tcp:
            item["ms"] += 200000000
        for item in self.media:
            item["time_ms"] += 200000000
        self.assertEqual(row, self.record())
        self.assertEqual((row["status"], row["original_reader"]), ("late", "0"))
        self.assertNotIn("key", row)
        self.assertNotIn("run", row)

    def test_limit_after_start_before_end_and_later(self):
        self.tcp[-1]["ms"] = 2300
        self.assertEqual(self.record()["reported_order"], "by_positive_window")
        self.tcp[-1]["ms"] += 1
        self.assertEqual(self.record()["reported_order"], "later_sample")

    def test_missing_limit_is_not_zero(self):
        del self.tcp[-1]["rwnd_limited"]
        row = self.record()
        self.assertEqual(row["reported_order"], "no_positive_limit_sample")
        self.assertIsNone(row["limit_max_ms"])
        self.tcp[-1]["rwnd_limited"] = 0
        self.assertEqual(self.record()["limit_max_ms"], 0)

    def test_no_requests_incomplete_and_unattributed(self):
        self.media.pop()
        self.assertEqual(self.record()["reported_order"], "no_feedback")
        self.media[0]["history_misses"] = None
        self.assertEqual(self.record()["reported_order"], "incomplete_windows")
        self.assertIsNone(self.record()["requests_observed"])
        self.run_row["tcp_reason"] = "missing_ack"
        row = self.record()
        self.assertEqual(row["reported_order"], "unattributed")
        self.assertIsNone(row["limit_max_ms"])
        self.assertIsNone(row["limit_sample_ms"])

    def test_timestamp_tie_missing_flow_and_counter_regression(self):
        self.tcp.append(dict(ms=1400, flow=1, rwnd_limited=2))
        with self.assertRaises(ValueError):
            self.record()
        self.tcp[-1].update(ms=1200, rwnd_limited=27)
        with self.assertRaises(ValueError):
            self.record()
        self.tcp[-1].update(ms=1430, flow=2)
        with self.assertRaises(ValueError):
            self.record()
        self.tcp.clear()
        with self.assertRaises(ValueError):
            self.record()

    def test_ambiguous_reader_and_corrupt_counts(self):
        self.datum["marker_reader"].append(self.reader)
        with self.assertRaises(ValueError):
            self.record()
        self.datum["marker_reader"].pop()
        self.reader["points"][-1][7] = 2
        with self.assertRaises(ValueError):
            self.record()

    def test_first_pause_cannot_explain_same_call(self):
        self.reader["first_gap_ms"] = 100
        for entry in self.reader["points"]:
            entry[7] = 3
        self.assertEqual(self.record()["gap_position"], "first_pause_same_call")

    def test_invalid_counters(self):
        for value in (True, 0.1, -1, None, float("nan"), float("inf")):
            self.media[1]["time_ms"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.record()
        self.media[1].update(time_ms=2300, history_misses=10)
        with self.assertRaises(ValueError):
            self.record()

    def test_slots_flags_and_attempt_order(self):
        for field, bad in (("marker_flag", 0), ("marker_flag", True), ("variant", "mismatch"),
                           ("key", "mismatch"), ("parallel", True), ("mode", "relay")):
            _, bad_attempt = packet()
            bad_attempt[field] = bad
            with self.subTest(field=field), self.assertRaises(ValueError):
                sample(bad_attempt, self.run_row, "H")
        with self.assertRaises(ValueError):
            audit([self.datum], [self.run_row], "H")
        with self.assertRaises(ValueError):
            audit([self.datum]*2, [self.run_row]*2, "H")

    def test_original_limit_trial_is_not_a_marker_trial(self):
        with self.assertRaises(ValueError):
            sample(self.datum, self.run_row, "Q")
        self.run_row.update(slot="Q00", arm="A")
        self.datum["pressure"] = self.datum.pop("marker_reader")
        self.datum.pop("marker_flag")
        self.assertEqual(sample(self.datum, self.run_row, "Q")["limit"], 65536)
        self.run_row.update(arm="B")
        with self.assertRaises(ValueError):
            sample(self.datum, self.run_row, "Q")

    def test_unknown_metadata_cannot_be_transcribed(self):
        for key in ("tcp_reason", "status", "reader_verified", "wake_status"):
            with self.subTest(field=key), self.assertRaises(ValueError):
                sample(self.datum, dict(self.run_row, **{key: "=formula"}), "H")

    def test_reported_missing_tcp_is_not_reconstructed(self):
        del self.datum["attributed_tcp"]
        self.run_row["tcp_reason"] = "byte_mismatch"
        row = self.record()
        self.assertIsNone(row["limit_readings"])
        self.assertEqual(row["first_positive_window"], 2)
        self.assertIsNone(row["feedback_end_ms"])
