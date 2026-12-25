import csv
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rtc_feedback_audit import audit, compare, segments, write


def sample(**kw):
    base = dict(
        window=1,
        window_ms=1000,
        freezeCount=1,
        freeze_ms=270,
        playout_meter=1,
        playout_epoch=2,
        playout_sequence=2,
        freeze_first=2,
        freeze_total=1,
        freeze_total_ms=270,
        feedback_withheld=0,
    )
    base.update(kw)
    return base


def header(**kw):
    base = dict(run="private stream", status="ok", freezes="4", freeze_ms="1069")
    base.update(kw)
    return base


def next_sample(**kw):
    base = sample(
        window=2,
        playout_sequence=5,
        freezeCount=0,
        freeze_ms=0,
        freeze_total=4,
        freeze_total_ms=1069,
        feedback_withheld=1,
    )
    return dict(base, **kw)


class FeedbackAudit(unittest.TestCase):
    def test_absent_incomplete_or_invalid_does_not_count_as_zero(self):
        for values, status in (
            ([], "empty"),
            ([sample(window_ms=True)], "incomplete"),
            ([sample(freeze_ms=None)], "incomplete"),
            ([sample(window=2)], "invalid_order"),
            ([sample(window=True)], "invalid_order"),
            ([sample(), sample()], "invalid_order"),
            ([sample(tx_final=1), sample()], "invalid_order"),
        ):
            out, gaps = compare(header(), values)
            self.assertEqual(out["coverage"], status)
            self.assertNotIn("delta_count", out)
            self.assertFalse(gaps)

    def test_negative_and_positive_differences_are_never_overwritten(self):
        values = [sample(), next_sample(), {"tx_final": 1}]
        out, gaps = compare(header(), values)
        self.assertEqual(out["coverage"], "comparable")
        self.assertEqual((out["server_count"], out["delta_count"], out["delta_ms"]), (1, 3, 799))
        self.assertEqual((out["unseen_count"], out["unseen_ms"]), (3, 799))
        self.assertEqual((out["missing"], out["withheld"], out["submitted_unmatched"]), (2, 1, 1))
        self.assertEqual(len(gaps), 1)
        self.assertEqual((gaps[0]["first"], gaps[0]["last"]), (3, 4))
        self.assertNotIn("window", gaps[0])
        negative, _ = compare(header(freezes="0", freeze_ms="0"), values)
        self.assertEqual((negative["delta_count"], negative["delta_ms"]), (-1, -270))

    def test_withheld_prefix_and_rejected_rows_remain_separate(self):
        out, gaps = segments([next_sample(feedback_withheld=2)])
        self.assertEqual((out["missing"], out["withheld"], out["submitted_unmatched"]), (3, 2, 1))
        self.assertEqual((gaps[0]["unseen_count"], gaps[0]["unseen_ms"]), (4, 1069))
        out, gaps = segments([sample(), next_sample(feedback_withheld=0)])
        self.assertEqual((out["withheld"], out["submitted_unmatched"]), (0, 2))

    def test_malformed_counters_never_produce_an_interval(self):
        for k, v in (
            ("freeze_total", False),
            ("feedback_withheld", 3),
            ("freeze_first", 1),
            ("playout_sequence", 2),
            ("playout_epoch", 1),
            ("freeze_first", 6),
            ("freeze_total", 0),
            ("freeze_total_ms", 269),
            ("freeze_total_ms", 120271),
            ("freeze_total_ms", 270.0),
            ("freeze_total", 20002),
            ("playout_meter", True),
            ("playout_sequence", 10**10),
            ("freeze_total_ms", None),
        ):
            with self.subTest(k=k, v=v):
                out, gaps = compare(header(), [sample(), next_sample(**{k: v})])
                self.assertEqual(out["trace"], "invalid")
                self.assertNotIn("unseen_count", out)
                self.assertFalse(gaps)

    def test_visibility_and_new_segment_reset_without_crossing(self):
        windows = [
            sample(),
            sample(window=2, playout_epoch=3),
            sample(window=3, playout_epoch=3, playout_sequence=8, freeze_first=8),
        ]
        out, gaps = segments(windows)
        self.assertEqual((out["trace"], out["segments"], out["missing"]), ("partial", 3, 0))
        self.assertFalse(gaps)
        with self.assertRaises(ValueError):
            segments([sample(), sample(playout_sequence=3, freeze_first=2, freeze_total=4)])

    def test_old_rows_and_partial_segments(self):
        plain = dict(window=1, window_ms=1000, freezeCount=0, freeze_ms=0)
        out, _ = compare(header(status="review"), [plain])
        self.assertEqual((out["trace"], out["coverage"]), ("absent", "no_completed_summary"))
        self.assertNotIn("delta_count", out)
        self.assertEqual(segments([plain, sample()])[0]["trace"], "partial")
        with self.assertRaises(ValueError):
            segments([plain, next_sample()])
        with self.assertRaises(ValueError):
            segments([sample(), dict(plain, window=2), next_sample(window=3)])

    def test_duplicates_and_export_only_allowlisted_fields(self):
        with TemporaryDirectory() as t:
            d = Path(t) / "rtc-b61"
            d.mkdir()

            def create(identical=True):
                expected = [header(), header(freezes="4" if identical else "5")]
                with (d / "avatar-engine-rtc-runs.csv").open("w", encoding="utf8", newline="") as f:
                    w = csv.DictWriter(f, fieldnames=list(expected[0]))
                    w.writeheader()
                    w.writerows(expected)
                with gzip.open(d / "media.jsonl.gz", "wt", encoding="utf8") as f:
                    for item in (sample(), next_sample()):
                        print(json.dumps(dict(item, run="private stream", text="not safe")), file=f)

            create()
            index, gaps = audit([d])
            self.assertEqual((len(index), len(gaps)), (1, 1))
            dest = Path(t) / "checked"
            write([d], dest)
            for p in dest.glob("*.csv"):
                text = p.read_text("utf8")
                self.assertNotIn("private", text)
                self.assertNotIn("not safe", text)
                self.assertEqual(len(text.splitlines()), 2)
            with self.assertRaises(FileExistsError):
                write([d], dest)
            create(False)
            with self.assertRaises(ValueError):
                audit([d])

    def test_ambiguous_missing_tail_does_not_synthesize_a_gap(self):
        row, extra = compare(header(), [sample()])
        self.assertEqual(row["delta_count"], 3)
        self.assertEqual(row["missing"], 0)
        self.assertFalse(extra)
        self.assertNotIn("when", row)
