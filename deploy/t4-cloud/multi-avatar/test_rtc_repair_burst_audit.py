from pathlib import Path
import unittest

from compare_rtc_trials import verify_switch
from rtc_repair_burst_audit import bursts, MODES, schedule, measure_runtime
from rtc_trial_dataset import matches_plan


def capture(**args):
    row = dict(nack_requests=11, history_misses=2, nack_coalesced=1,
               rtx_burst_enabled=1, rtx_burst_calls=8, rtx_burst_tcp=8,
               rtx_burst_groups=1, rtx_burst_yields=1, rtx_burst_us=20)
    row.update(args)
    return row


class RepairChecks(unittest.TestCase):
    def test_missing_browser_is_not_a_disagreement(self):
        server = dict(repair_burst="yield", media=[capture()])
        peer = dict(repair_burst="yield", slice_tcp=True)
        def reason(a, b, n=1):
            return measure_runtime(a,b,"yield","calibrated",n)["burst_result"]
        self.assertEqual(reason(server,peer),"measured")
        self.assertEqual(reason(server,{}),"runtime_missing")
        self.assertEqual(reason(server,dict(peer,slice_tcp=None)),"runtime_missing")
        self.assertEqual(reason(dict(server,repair_burst=None),peer),"runtime_missing")
        self.assertEqual(reason(server,dict(peer,slice_tcp=1)),"runtime_switch")
        self.assertEqual(reason(server,dict(repair_burst="observe")),"runtime_switch")
        self.assertEqual(reason(dict(server,repair_burst="observe"),{}),"runtime_switch")
        self.assertEqual(reason(dict(server,media=[capture(rtx_burst_enabled=0)]),{}),"runtime_switch")
        self.assertEqual(reason(server,{},2),"coverage")

    def test_plan(self):
        root = Path(__file__).resolve().parents[3] / "docs"
        rows = schedule(root / "avatar-engine-rtc-b471-locked.csv")
        self.assertEqual("".join(x["arm"] for x in rows), "AB" + "ABBA" * 6)
        self.assertEqual(sum(int(x["questions"]) for x in rows), 117)
        for x in rows:
            self.assertEqual(x["repair_burst"], MODES[x["arm"]])
        with self.assertRaises(ValueError):
            schedule(root / "avatar-engine-rtc-b457-locked.csv")

    def test_cross_window_completion_and_wait(self):
        first = capture(rtx_burst_calls=7, rtx_burst_tcp=7, rtx_burst_groups=0,
                        rtx_burst_yields=0, rtx_burst_us=0)
        second = capture(nack_requests=3, rtx_burst_calls=1, rtx_burst_tcp=1, rtx_burst_us=0)
        third = capture(nack_requests=3, rtx_burst_calls=0, rtx_burst_tcp=0,
                        rtx_burst_groups=0, rtx_burst_yields=0)
        self.assertEqual(bursts([first], "yield", "calibrated")["burst_result"], "incomplete")
        result = bursts([first, second, third], "yield", "calibrated")
        self.assertEqual(result["burst_result"], "measured")
        self.assertEqual((result["burst_us"], result["burst_calls"], result["burst_groups"],
                          result["burst_triggered_windows"]), (20, 8, 1, 1))
        self.assertEqual(bursts([second, first], "yield", "calibrated")["burst_result"], "contradiction")

    def test_observation_without_trigger(self):
        for active, mode in enumerate(MODES.values()):
            data = capture(rtx_burst_enabled=active, rtx_burst_groups=0, rtx_burst_yields=0,
                           rtx_burst_us=0, rtx_burst_tcp=0)
            out = bursts([data], mode, "ordinary")
            self.assertEqual((out["burst_result"], out["burst_yields"]), ("measured", 0))
            self.assertEqual(bursts([], mode, "ordinary")["burst_result"], "missing")
            self.assertIsNone(bursts([], mode, "ordinary")["burst_yields"])
            self.assertEqual(bursts([dict(data, rtx_burst_tcp=1)], mode, "ordinary")["burst_result"],
                             "contradiction")

    def test_reject_modified_or_unobserved_media(self):
        for key, value in (("rtx_burst_enabled", True), ("rtx_burst_calls", 9),
                           ("history_misses", -1), ("nack_requests", 1),
                           ("nack_coalesced", None), ("rtx_burst_groups", 2),
                           ("rtx_burst_yields", 0), ("rtx_burst_tcp", 7),
                           ("rtx_burst_us", 0.0), ("rtx_burst_tcp", 9)):
            with self.subTest(key=key):
                data = capture(**{key: value})
                self.assertNotEqual(bursts([data], "yield", "calibrated")["burst_result"], "measured")
        self.assertEqual(bursts([capture()], "observe", "calibrated")["burst_result"], "runtime_switch")
        control = capture(rtx_burst_enabled=0, rtx_burst_yields=0)
        self.assertEqual(bursts([control], "observe", "calibrated")["burst_result"], "contradiction")

    def test_plan_driver_and_both_peers(self):
        for arm, mode in MODES.items():
            plan = dict(arm=arm, mode="ordinary", build="b", config="b4slice",
                        slice_tcp="1", repair_burst=mode, tx_trace="0", yield_repeats="0")
            peer = dict(trial="b3", slice_tcp=True, repair_burst=mode)
            w = dict(variant="b4slice", build="b", mode="ordinary", repair_burst=mode,
                     result=dict(transport=peer), stats=dict(repair_burst=mode))
            self.assertTrue(matches_plan(w, plan))
            for altered in (dict(w, repair_burst=None), dict(w, stats={"x":1}),
                            dict(w, result=dict(transport=dict(peer, repair_burst=""))),
                            dict(w, variant="b4small")):
                self.assertFalse(matches_plan(altered, plan))
            self.assertFalse(matches_plan(w, dict(plan, arm="C")))
            self.assertFalse(matches_plan(w, {k:v for k,v in plan.items() if k != "repair_burst"}))

    def test_strict_cross_check(self):
        for enabled, mode in enumerate(MODES.values()):
            data = capture(rtx_burst_enabled=enabled, rtx_burst_yields=enabled, rtx_burst_us=enabled*3)
            out = bursts([data], mode, "calibrated")
            row = dict(config="b4slice", run="r", slice_enabled="True", small_enabled="False",
                       pause_enabled="False", pause_vad="600", pause_kiosk="True", pause_barge="False",
                       margin_enabled="False", mode="calibrated", windows="1",
                       nack_requests="11", missed="2", coalesced="1",
                       **{k: str(v) for k, v in out.items()})
            verify_switch(row, "repair-burst", bool(enabled))
            with self.assertRaises(ValueError):
                verify_switch(row, "display", bool(enabled))
            for key, value in (("burst_result","missing"), ("repair_burst",""), ("burst_yields","2"),
                               ("burst_groups","2"), ("burst_peak_us","9"), ("windows","2"),
                               ("burst_triggered_windows","0"), ("burst_us","-1"), ("burst_calls","7"),
                               ("mode","ordinary"), ("nack_requests","9"), ("missed","1")):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    verify_switch(dict(row, **{key:value}), "repair-burst", bool(enabled))


if __name__ == "__main__":
    unittest.main()
