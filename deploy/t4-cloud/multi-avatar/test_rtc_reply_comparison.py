import csv
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import rtc_reply_comparison as audit
from test_rtc_latency import run, script, voice


def fixture(count=6):
    plan, runs, turns, voices = [], [], [], []
    for i in range(count):
        name = f"X{i:02}"
        r = run(name, route_before="12", route_after="12", released="True", config="test",
                browser="edge", material="fictional", lip="cpu", build="b1", block="m3")
        runs.append(r)
        plan.append(dict(r, phase="locked", required_route="direct_udp", question_file="fixture"))
        for t in script(slot=name):
            cost = 1200 if not i else 20*i
            t["firstMs"] += cost
            t["browserMs"] += cost
            turns.append(t)
            voices.append(dict(voice(), run=name, server_index=t["turn"],
                               tail_to_reply_ms=t["firstMs"], play_notice_to_sound_ms=t["browserMs"]))
    return plan, runs, turns, voices


def compare(parts):
    return audit.analyze("set01", *parts)[1]


class ReplyTests(unittest.TestCase):
    def test_positions_use_other_runs_only_and_actual_segments_add_up(self):
        sample = compare(fixture())
        row = sample[0]
        self.assertEqual(row["peers"], 5)
        self.assertEqual((row["reference"], row["extra_ms"]), ("X03", 1140))
        self.assertEqual((row["largest"], row["unanimous"]), ("after_notice", 1))
        self.assertEqual([r["turn"] for r in sample if r["p95"]], [5])
        for r in sample:
            self.assertEqual(r["extra_ms"],
                             sum(r["delta_"+k] for k in audit.PARTS)+r["delta_residual"])

    def test_conflicting_and_equal_deltas(self):
        row = dict.fromkeys(audit.PARTS, 400)
        row.update(sound=2000, slot="X", reason="")
        a = dict(row, stop=200, sound=1800, slot="A")
        b = dict(row, render=190, sound=1790, slot="B")
        c = dict(row, stop=300, render=300, sound=1800, slot="C")
        self.assertEqual(audit.largest(row, c), "tie")
        self.assertEqual(audit.largest(c, row), "none")
        audit.compare(row, [row, a, b, c])
        self.assertEqual((row["reference"], row["largest"], row["agreeing_peers"],
                          row["unanimous"]), ("A", "stop", 1, 0))

    def test_lower_middle_of_four_remaining_peers(self):
        row = compare(fixture(5))[0]
        self.assertEqual((row["reference"], row["peers"]), ("X02", 4))

    def test_diagnostic_late_and_failed_releases_cannot_be_controls(self):
        scenario = fixture()
        scenario[0][1]["phase"] = "diagnostic"
        scenario[1][2]["status"] = "late"
        scenario[1][3]["released"] = "False"
        rows = compare(scenario)
        self.assertEqual(rows[0]["reason"], "sparse")
        self.assertEqual(rows[0]["peers"], 2)
        self.assertEqual(rows[6]["reason"], "diagnostic")
        self.assertIsNone(rows[6]["p95"])
        self.assertEqual(rows[12]["reason"], "incomplete")
        self.assertEqual(rows[18]["reason"], "incomplete")
        self.assertNotIn("reference", rows[0])

    def test_arm_build_network_and_prompt_exclusion(self):
        for key, value in [("arm", "B"), ("build", "b2"), ("browser", "other"),
                           ("profile", "shaped"), ("question_file", "other"), ("lip", "gpu")]:
            with self.subTest(key=key):
                s = fixture(4)
                for group in s[:2]:
                    group[3][key] = value
                self.assertEqual(compare(s)[0]["reason"], "sparse")

    def test_not_discarding_a_misaligned_tail(self):
        s = fixture()
        for i in (4, 5):
            s[2][i]["firstMs"] += 60
            s[3][i]["tail_to_reply_ms"] += 60
        row = compare(s)[4]
        self.assertEqual((row["p95"], row["reason"], row["over3s"]), (1, "residual", 1))
        self.assertNotIn("reference", row)
        self.assertEqual(compare(s)[10]["peers"], 4)

    def test_wire_clock_conflict_or_missing_report_is_explicit(self):
        s = fixture()
        s[3][0].update(created_arrival_ms=144, pcm_arrival_ms=679)
        s[3][1].update(pcm_queue_ms=None)
        t = compare(s)
        self.assertEqual((t[0]["reason"], t[1]["reason"]), ("disagree", "trace"))
        s[3].pop(4)
        self.assertEqual(compare(s)[0]["reason"], "trace_count")

    def test_ice_protocol_and_relay_transport_are_independent(self):
        r = fixture()[1][0]
        r.update(ice="relay", relay="tcp")
        self.assertTrue(audit.same_path(r, "turn_tcp"))
        self.assertFalse(audit.same_path(r, "direct_udp"))
        self.assertFalse(audit.same_path(r, "turn_udp"))
        r["route_after"] = "35"
        self.assertFalse(audit.same_path(r, "turn_tcp"))

    def test_fail_closed_on_invalid_source_or_crossed_identity(self):
        for table, key, value in [(0, "config", ""), (0, "model", "other"), (0, "build", "b2"),
                                  (0, "questions", 3), (0, "question_file", ""),
                                  (1, "route_before", "1"), (1, "protocol", "tcp"),
                                  (2, "turn", 2), (3, "server_index", 2), (1, "slot", "X02")]:
            with self.subTest(table=table, key=key):
                s = fixture()
                s[table][0][key] = value
                with self.assertRaises(ValueError):
                    compare(s)
        s = fixture()
        s[0].pop()
        with self.assertRaises(ValueError):
            compare(s)

    def test_reports_can_be_reproduced_without_overwriting_prior_work(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)
            inputs = fixture(4)
            for name, records in zip(("locked", "runs", "turns", "voice"), inputs):
                with (base / f"avatar-engine-rtc-{name}.csv").open("w", newline="") as f:
                    out = csv.DictWriter(f, tuple(records[0]))
                    out.writeheader()
                    out.writerows(records)
            path = base / "avatar-engine-rtc-locked.csv"
            a, t = audit.audit("set01", path, base)
            for folder in ("first", "second"):
                audit.export(a, t, base / folder)
            for n in ("attempts.csv", "turns.csv"):
                self.assertEqual((base/"first"/n).read_bytes(), (base/"second"/n).read_bytes())
                self.assertNotIn("fictional", (base/"first"/n).read_text())
            with self.assertRaises(ValueError):
                audit.export(a, t, base / "first")
