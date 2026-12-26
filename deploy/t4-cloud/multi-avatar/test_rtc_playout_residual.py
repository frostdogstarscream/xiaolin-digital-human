import csv
import gzip
import json
from pathlib import Path
import tempfile
import unittest

from rtc_playout_residual import audit, export, inspect, selected_windows


def sample(i, **extra):
    item = dict(window=i, window_ms=1000, route_id=3, freezeCount=int(i == 1),
                freeze_ms=0, framesDecoded=49, video_buffer_ms=240, audio_buffer_ms=239)
    item.update(extra)
    return item


class ResidualTests(unittest.TestCase):
    def test_not_an_initial_or_later_unrelated_buffer(self):
        stats, segments = inspect([sample(1, freezeCount=0), sample(2, freeze_ms=150),
                                   sample(3, video_buffer_ms=239), sample(4), sample(5), sample(6)])
        self.assertEqual((stats["triggers"], stats["marked"]), (1, 0))
        self.assertEqual([s["end"] for s in segments], ["below"])
        self.assertIsNone(segments[0]["peak_video"])

    def test_exact_boundaries_and_emission_counts(self):
        stats, events = inspect([sample(1, audio_buffer_ms=None, framesDecoded=0),
                                 sample(2, window_ms=500, framesDecoded=24),
                                 sample(3, video_buffer_ms=500, audio_buffer_ms=240),
                                 sample(4, framesDecoded=48), sample(5, video_buffer_ms=100)])
        self.assertEqual((stats["missing"], stats["measured"]), (1, 4))
        self.assertEqual((stats["marked"], stats["marked_ms"]), (1, 2500))
        self.assertEqual((stats["decoded_49"], stats["both_high"], stats["video_500"]), (1, 1, 1))
        self.assertEqual((events[0]["end"], events[0]["peak_video"]), ("below", 500))

    def test_no_overlap_or_trigger_in_the_recorded_duration(self):
        items = [sample(i, freezeCount=int(i in (1, 2, 6))) for i in range(1, 10)]
        stats, events = inspect(items)
        self.assertEqual([s["end"] for s in events], ["freeze", "freeze", "end"])
        self.assertEqual([s["windows"] for s in events], [0, 3, 3])
        self.assertEqual((stats["comparable"], stats["marked"], stats["marked_ms"]), (2, 2, 6000))

    def test_do_not_extend_across_missing_values(self):
        for broken in (dict(audio_buffer_ms=None), dict(video_buffer_ms=False),
                       dict(window_ms=499), dict(window_ms=1801), dict(framesDecoded=0),
                       dict(freezeCount=-1), dict(freeze_ms=float("nan")), dict(route_id=True)):
            with self.subTest(broken=broken):
                stats, parts = inspect([sample(1), sample(2, **broken), sample(3), sample(4), sample(5)])
                self.assertEqual((stats["missing"], stats["marked"], parts[0]["end"]), (1, None, "missing"))

    def test_a_gap_or_route_change_starts_no_new_sequence(self):
        for extra, reason in ((sample(4), "gap"), (sample(3, route_id=2), "route")):
            stats, parts = inspect([sample(1), sample(2), extra, sample(5)])
            self.assertEqual((stats["marked"], parts[0]["windows"], parts[0]["end"]), (0, 1, reason))

    def test_both_duration_and_window_count_required(self):
        for duration, number in ((800, 3), (1800, 2)):
            stats, events = inspect([sample(i, window_ms=duration) for i in range(1, number + 2)])
            self.assertEqual(stats["marked"], 0)
            self.assertEqual(events[0]["end"], "end")

    def test_out_of_order_duplicate_or_invalid_index(self):
        for i in (0, 1, 2, False, None):
            with self.assertRaises(ValueError):
                inspect([sample(1), sample(2), sample(i)])

    def test_only_sustained_windows_are_linked_to_their_own_trigger(self):
        rows = [sample(i, freezeCount=int(i in (1, 3, 7)), presented_fps=49)
                for i in range(1, 11)]
        rows[3]["presented_fps"] = True
        rows[4]["framesDecoded"] = 48
        rows[7]["presented_fps"] = 48
        _, segments = inspect(rows)
        detail = list(selected_windows("Z01", rows, segments))
        self.assertEqual([v["anchor"] for v in detail], [3, 3, 3, 7, 7, 7])
        self.assertEqual([v["window"] for v in detail], [4, 5, 6, 8, 9, 10])
        self.assertEqual([v["both_49"] for v in detail], [None, 0, 1, 0, 1, 1])
        self.assertIsNone(detail[0]["presented_fps"])

    def test_missing_trial_and_failed_run_remain_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runs = root / "avatar-engine-rtc-runs.csv"
            runs.write_text("run,slot,arm,status,mode\na,X00,A,late,ordinary\nb,X01,B,ok,ordinary\n", encoding="utf8")
            with gzip.open(root / "media.jsonl.gz", "wt", encoding="utf8") as f:
                for i in range(1, 5):
                    f.write(json.dumps(dict(sample(i), run="a", ignored="private")) + "\n")
            output = root / "fresh"
            self.assertEqual(export(root, output), (2, 1))
            with (output / "runs.csv").open(encoding="utf8") as f:
                first, missing = csv.DictReader(f)
            self.assertEqual((first["status"], first["marked"], missing["marked"]), ("late", "1", ""))
            self.assertNotIn("private", (output / "segments.csv").read_text("utf8"))
            self.assertNotIn("private", (output / "windows.csv").read_text("utf8"))
            with (output / "windows.csv").open(encoding="utf8") as f:
                detail = list(csv.DictReader(f))
            self.assertEqual([(r["slot"], r["both_49"]) for r in detail], [("X00", "")] * 3)
            with self.assertRaises(FileExistsError):
                export(root, output)
            runs.write_text(runs.read_text("utf8").replace("a,X00", "c,X00"), encoding="utf8")
            with self.assertRaises(ValueError):
                audit(root)
