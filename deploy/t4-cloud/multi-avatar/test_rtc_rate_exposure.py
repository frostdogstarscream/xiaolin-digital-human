import csv
import gzip
import json
from pathlib import Path
import tempfile
import unittest

import rtc_rate_exposure as exposure
from rtc_start_quality import startup


def raw(n, rate=800):
    return [dict(run="local", window=i, window_ms=1000, video_kbps=rate,
                 sent_frames=50, framesReceived=50, framesDecoded=50,
                 max_frame_bytes=7211, freezeCount=0) for i in range(1, n+1)]


def evaluate(rows):
    return exposure.summarize(rows, list(exposure.blocks(rows)))


class ExposureTests(unittest.TestCase):
    def test_unchanged_initial_rule_and_later_low(self):
        rows = raw(12)
        for row in rows[:4]:
            row["video_kbps"] = 8000
        before = json.dumps(rows)
        result = evaluate(rows)
        self.assertEqual(result["first_low"], startup(rows)["low"])
        self.assertEqual(result["first_low"], 0)
        self.assertEqual(result["later_low"], 2)
        self.assertEqual(result["low_ms"], 8000)
        self.assertEqual(result["longest_ms"], 8000)
        self.assertEqual(result["low_smooth"], 2)
        self.assertEqual(json.dumps(rows), before)

    def test_window_count_and_weighted_mean_both_required(self):
        rows = raw(4, 900)
        rows[3].update(video_kbps=1700)
        self.assertEqual(evaluate(rows)["low"], 0)  # exactly 1100
        rows[3]["window_ms"] = 999
        self.assertEqual(evaluate(rows)["low"], 1)
        rows[3]["window_ms"] = 1800
        self.assertEqual(evaluate(rows)["low"], 0)
        for row in rows[:2]:
            row.update(video_kbps=0)
        rows[2].update(video_kbps=1100)
        self.assertEqual(evaluate(rows)["low"], 0)

    def test_missing_sender_breaks_chain_without_moving_boundary(self):
        rows = raw(15)
        rows[5]["max_frame_bytes"] = 0
        result = evaluate(rows)
        self.assertEqual(result["measured"], 2)
        self.assertEqual(result["partial"], 3)
        self.assertEqual(result["unknown"], 1)
        self.assertEqual(result["measured_ms"], 8000)
        self.assertEqual(result["longest_ms"], 4000)
        self.assertEqual([r["first"] for r in exposure.blocks(rows)], [1, 5, 9, 13])

    def test_missing_freeze_not_zero(self):
        for bad in (None, -1, 0.4, False):
            rows = raw(4)
            rows[0]["freezeCount"] = bad
            summary = evaluate(rows)
            self.assertEqual(summary["low_missing_freeze"], 1)
            self.assertIsNone(summary["low_smooth"])

    def test_decode_threshold_and_independent_freeze(self):
        rows = raw(4)
        rows[0]["framesDecoded"] = 46
        self.assertEqual(evaluate(rows)["low_smooth"], 1)
        rows[0]["framesDecoded"] -= 1
        self.assertEqual(evaluate(rows)["low_smooth"], 0)
        rows[0].update(framesDecoded=50, freezeCount=1)
        self.assertEqual(evaluate(rows)["low_smooth"], 0)

    def test_unknown_is_never_a_good_rate(self):
        for field, value in (("video_kbps", float("nan")), ("framesDecoded", -1),
                             ("window_ms", 1801), ("window_ms", 499), ("sent_frames", None)):
            rows = raw(4)
            rows[2][field] = value
            summary = evaluate(rows)
            self.assertEqual(summary["unknown"], 1)
            self.assertIsNone(summary["low"])
            self.assertIsNone(summary["longest_ms"])
            self.assertIsNone(summary["low_smooth"])

    def test_empty_or_partial_is_not_success(self):
        for n in range(4):
            result = evaluate(raw(n))
            self.assertEqual(result["partial"], n)
            self.assertIsNone(result["first_low"])
            self.assertIsNone(result["later_low"])
            self.assertIsNone(result["low_ms"])

    def test_missing_or_reordered_indices_fail_closed(self):
        for value in (2, 4, 6, True, 5.0):
            rows = raw(8)
            rows[4]["window"] = value
            with self.assertRaises(ValueError):
                evaluate(rows)

    def test_boundaries_and_failed_attempt(self):
        runs = [dict(run="local", slot="L00", windows=3),
                dict(run="empty", slot="L01", windows=""),
                dict(run="other", slot="L02", windows="3")]
        media = raw(3) + [dict(row, run="other") for row in raw(3)]
        summary, details = exposure.audit(runs, media)
        self.assertEqual([v["slot"] for v in summary], ["L00", "L01", "L02"])
        self.assertEqual(len(details), 2)
        self.assertTrue(all(v["low"] is None for v in summary))
        with self.assertRaises(ValueError):
            exposure.audit(runs, media[:-1])

    def test_reject_mismatched_or_ambiguous_inputs(self):
        run = dict(run="local", slot="L00")
        for runs in ([], [run, run], [run, dict(run, run="other")],
                     [dict(run, run="other")], [dict(run, slot="user name")]):
            with self.assertRaises(ValueError):
                exposure.audit(runs, raw(4))

    def test_export_no_ids_or_private_fields_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            name = "avatar-engine-rtc-runs.csv"
            (root / name).write_text("run,slot,windows\nlocal,K02,4\n", encoding="utf8")
            with gzip.open(root / "media.jsonl.gz", "wt", encoding="utf8") as f:
                for row in raw(4):
                    f.write(json.dumps(dict(row, message="private")) + "\n")
            exposure.export(root, root / "proof")
            for path in (root / "proof").iterdir():
                text = path.read_text("utf8")
                self.assertNotIn("local", text)
                self.assertNotIn("private", text)
                self.assertEqual(list(csv.DictReader(text.splitlines()))[0]["slot"], "K02")
            with self.assertRaises(FileExistsError):
                exposure.export(root, root / "proof")
