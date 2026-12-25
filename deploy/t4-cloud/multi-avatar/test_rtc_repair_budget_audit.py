from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from compare_rtc_trials import verify_switch
from rtc_repair_budget_audit import MODES, measure, schedule
from rtc_trial_dataset import matches_plan


def sample(enabled=0, **changes):
    values = dict(window=1, nack_requests=12, history_misses=2, nack_coalesced=1,
                  rtx_first=5, rtx_repeat=4, rtx_tcp_repeat=3, rtx_tcp_bytes=3600,
                  rtx_excess=2, rtx_excess_bytes=2400, rtx_skipped=enabled*2,
                  rtx_limit=enabled)
    return dict(values, **changes)


class RepairEvidenceTests(unittest.TestCase):
    def test_locked_schedule_with_interleaved_routes(self):
        path = Path(__file__).resolve().parents[3]/"docs"/"avatar-engine-rtc-b4101-locked.csv"
        plan = schedule(path)
        self.assertEqual(len(plan), 40)
        self.assertEqual([p["slot"] for p in plan], [f"R{i:02d}" for i in range(40)])
        self.assertTrue(all(p["repair_budget"] == MODES[p["arm"]] for p in plan))
        self.assertTrue(all(p["phase"] == "diagnostic" for p in plan[:4]))
        for name in ("ordinary", "calibrated", "calibrated_rate"):
            rows = [p for p in plan[4:] if p["mode"] == name]
            self.assertEqual("".join(p["arm"] for p in rows), "ABBA" * 3)
            self.assertEqual(len(set(r["block"] for r in rows)), 3)
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"altered.csv"
            p.write_bytes(path.read_bytes().replace(b"R00", b"R01"))
            with self.assertRaises(ValueError):
                schedule(p)

    def test_both_arms_keep_opportunity_distinct_from_action(self):
        for enabled, mode in enumerate(MODES.values()):
            out = measure([sample(enabled), sample(enabled, window=2)], mode, "calibrated")
            self.assertEqual(out["budget_result"], "measured")
            self.assertEqual(out["budget_skipped"], 4*enabled)
            self.assertEqual(out["budget_excess"], 4)
            self.assertEqual(out["budget_excess_bytes"], 4800)
            self.assertEqual(out["budget_exposed"], 2)
            self.assertEqual(out["budget_windows"], 2)

    def test_no_exposure_is_a_distinct_measured_state(self):
        out = measure([sample(rtx_tcp_repeat=0, rtx_tcp_bytes=0, rtx_excess=0,
                              rtx_excess_bytes=0)], "observe", "ordinary")
        self.assertEqual(out["budget_result"], "measured")
        self.assertEqual(out["budget_exposed"], 0)
        self.assertEqual(measure([], "observe", "ordinary")["budget_result"], "missing")
        with self.assertRaises(ValueError):
            measure([], "limit", "unregistered")
        with self.assertRaises(ValueError):
            measure([], "yes", "calibrated")

    def test_missing_mixed_route_and_unaccounted_packets(self):
        for field, val in (("window", 2), ("nack_requests", 11), ("rtx_first", 6),
                           ("history_misses", False), ("rtx_limit", 1), ("rtx_skipped", 2),
                           ("rtx_tcp_repeat", 5), ("rtx_tcp_bytes", None), ("rtx_excess", 4),
                           ("rtx_excess_bytes", 0), ("rtx_excess_bytes", 3601),
                           ("rtx_tcp_bytes", -1), ("nack_coalesced", 1.0)):
            with self.subTest(field=field, value=val):
                out = measure([sample(**{field: val})], "observe", "calibrated_rate")
                self.assertNotEqual(out["budget_result"], "measured")
        self.assertEqual(measure([sample()], "observe", "ordinary")["budget_result"], "contradiction")
        self.assertEqual(measure([sample(1, rtx_skipped=1)], "limit", "calibrated")["budget_result"],
                         "contradiction")

    def test_plan_controller_and_both_peers(self):
        for arm, mode in MODES.items():
            plan = dict(arm=arm, mode="ordinary", build="b", config="b4slice",
                        slice_tcp="1", repair_budget=mode, tx_trace="0", yield_repeats="0")
            peer = dict(trial="b3", slice_tcp=True, repair_budget=mode)
            w = dict(variant="b4slice", build="b", mode="ordinary", repair_budget=mode,
                     result=dict(transport=peer), stats=dict(repair_budget=mode))
            self.assertTrue(matches_plan(w, plan))
            for altered in (dict(w, repair_budget=None), dict(w, stats={"x": 1}),
                            dict(w, result=dict(transport=dict(peer, repair_budget=""))),
                            dict(w, repair_burst="observe"), dict(w, variant="b4small")):
                self.assertFalse(matches_plan(altered, plan))
            self.assertFalse(matches_plan(w, dict(plan, arm="C")))
            self.assertFalse(matches_plan(w, {k:v for k,v in plan.items() if k != "repair_budget"}))

    def test_comparison_rejects_unverified_and_unlabelled_aggregate(self):
        for enabled, mode in enumerate(MODES.values()):
            out = measure([sample(enabled)], mode, "calibrated")
            row = dict(config="b4slice", run="r", slice_enabled="True", small_enabled="False",
                       pause_enabled="False", pause_vad="600", pause_kiosk="True", pause_barge="False",
                       margin_enabled="False", mode="calibrated", windows="1",
                       nack_requests="12", missed="2", coalesced="1", **{k: str(v) for k, v in out.items()})
            verify_switch(row, "repair-budget", bool(enabled))
            with self.assertRaises(ValueError):
                verify_switch(row, "repair-burst", bool(enabled))
            for key, value in (("budget_result","missing"), ("repair_budget",""), ("budget_skipped","1"),
                               ("budget_excess","2.5"), ("budget_excess_bytes","-3"), ("windows","2"),
                               ("budget_exposed","0"), ("budget_tcp_bytes","0"), ("budget_repeat","1"),
                               ("mode","ordinary"), ("nack_requests","9"), ("missed","1")):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    verify_switch(dict(row, **{key: value}), "repair-budget", bool(enabled))
