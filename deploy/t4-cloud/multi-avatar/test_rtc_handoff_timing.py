import csv
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rtc_handoff_timing import analyze, export, measure


def timeline():
    events = [dict(attempt=1, tier=1, probe=False, ms=100, injected=True, closedMs=120),
              dict(attempt=2, tier=3, probe=False, ms=150, selected="tcp", readyMs=210,
                   frameMs=280, closedMs=920),
              dict(attempt=3, tier=1, probe=True, ms=420, closedMs=800),
              dict(attempt=4, tier=2, probe=False, ms=1820, closedMs=1823, injected=True),
              dict(attempt=5, tier=3, probe=False, ms=3400, selected="tcp", readyMs=3540, frameMs=3580)]
    frames = [dict(frame=n, presentation_ms=t) for n, t in
              [(1,270), (2,290), (29,780), (35,900), (1,3570), (2,3590)]]
    return dict(overflow=0, frames=6), events, frames


class HandoffTests(unittest.TestCase):
    def test_retry_uses_both_media_peers_never_the_probe(self):
        out = measure(*timeline())
        self.assertEqual(out["evidence"], "handoff")
        self.assertEqual((out["same_peak_ms"], out["same_ge120"]), (490, 2))
        parts = [out[k] for k in ("before_close_ms", "next_description_ms", "retry_ms",
                                  "connect_ms", "to_frame_ms")]
        self.assertEqual(parts, [20, 900, 1580, 140, 30])
        self.assertEqual(sum(parts), out["gap_ms"])
        self.assertEqual(out["gap_ms"], 2670)
        self.assertEqual((out["close_to_callback_ms"], out["callback_offset_ms"]), (2660, 10))

    def test_no_retry_no_invented_wait(self):
        run, events, frames = timeline()
        del events[3]
        events[3].update(attempt=4, selected="udp", tier=2)
        out = measure(run, events, frames)
        self.assertEqual(out["retry_ms"], 0)
        self.assertEqual(out["gap_ms"], 2670)

    def test_same_player_even_with_a_long_stall_is_never_a_zero_time_switch(self):
        run, events, frames = timeline()
        del events[1]["closedMs"]
        out = measure(dict(run, frames=4), events[:3], frames[:4])
        self.assertEqual(out["evidence"], "steady")
        self.assertEqual(out["same_ge120"], 2)
        self.assertIsNone(out["gap_ms"])

    def test_observations_on_one_frame_clock_required(self):
        for index, changes in ((4, {"frame": 2}), (4, {"frame": 36}), (3, {"presentation_ms": 945}),
                               (2, {"frame": 2}), (2, {"presentation_ms": 205}),
                               (0, {"frame": 3}), (0, {"presentation_ms": None}),
                               (4, {"presentation_ms": 3582}), (5, {"frame": True})):
            run, events, frames = timeline()
            frames[index].update(changes)
            with self.subTest(changes=changes):
                out = measure(run, events, frames)
                self.assertNotIn(out["evidence"], ("steady", "handoff"))
                self.assertIsNone(out["gap_ms"])

    def test_missing_peer_overlap_reordering_and_reset_are_distinct(self):
        for index, changes in ((0, {"closedMs": 201}), (1, {"selected": ""}),
                               (1, {"ms": 75}), (1, {"readyMs": 320}), (2, {"probe": "0"}),
                               (2, {"attempt": 1}), (3, {"closedMs": 4100}), (4, {"injected": True}),
                               (2, {"frameMs": 600}),
                               (4, {"selected": "udp"}), (4, {"frameMs": None})):
            run, events, frames = timeline()
            events[index].update(changes)
            with self.subTest(changes=changes):
                out = measure(run, events, frames)
                self.assertNotIn(out["evidence"], ("steady", "handoff"))
                self.assertIsNone(out["gap_ms"])

    def test_unknown_coverage_is_not_steady(self):
        run, events, frames = timeline()
        for patch in ({"frames":7}, {"overflow":1}, {"overflow":None}):
            self.assertIsNone(measure(dict(run, **patch), events, frames)["gap_ms"])
        self.assertEqual(measure(run, events, [])["evidence"], "coverage")

    def tables(self, root, bad="", repeat=False):
        def write(name, rows):
            with (root/f"avatar-engine-rtc-{name}.csv").open("w", newline="", encoding="utf8") as f:
                w = csv.DictWriter(f, fieldnames=sorted(set().union(*rows)))
                w.writeheader()
                w.writerows(rows)
        run, events, frames = timeline()
        runs = [dict(run, run="source", slot="V01", status="failed", recovery_issues="incomplete_session"),
                dict(run, run="other", slot="V02", status="ok", recovery_issues="absent_vote")]
        if bad == "label":
            runs[0]["slot"] = "=HYPERLINK()"
        if bad == "order":
            runs.reverse()
        write("runs", runs)
        rows = [dict(e, run=r) for r in ("source", "other") for e in events]
        if bad == "loose":
            rows[0]["run"] = "unlisted"
        write("events", rows)
        with gzip.open(root/"frames.jsonl.gz", "wt", encoding="utf8") as f:
            for r in ["source", "other"] + (["source"] if repeat else []):
                for frame in frames:
                    f.write(json.dumps(dict(frame, run=r))+"\n")

    def test_publish_only_validated_slots_and_numeric_timing_preserve_failed_sources(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.tables(root)
            path = root/"handoffs.csv"
            obs = export(root, path)
            self.assertEqual([w["status_ok"] for w in obs], [0, 1])
            self.assertEqual([w["transition_ok"] for w in obs], [0, 0])
            self.assertEqual([w["gap_ms"] for w in obs], [2670, 2670])
            self.assertNotIn("other", path.read_text("utf8"))
            with self.assertRaises(FileExistsError):
                export(root, path)

    def test_unbound_duplicate_and_reordered_groups_fail_closed(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for bad in ("label", "loose", "repeat", "order"):
                self.tables(root, bad, repeat=bad == "repeat")
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    analyze(root)
