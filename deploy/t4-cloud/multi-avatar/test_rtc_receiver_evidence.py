import copy
import json
from pathlib import Path
import tempfile
import unittest

from rtc_receiver_audit import assess, registered
from rtc_trial_dataset import matches_plan
from rtc_receiver_evidence import rate_evidence, wake_evidence


class ReceiverEvidence(unittest.TestCase):
    def setUp(self):
        self.sample = [dict(firstMs=201, secondMs=209, doneMs=150, countAtCheck=0)]
        self.trace = dict(pending=None, dropped=0, events=[
            dict(firstMs=200, secondMs=209, doneMs=151, firstMinusDoneMs=49, reason="observed")])
        self.media = [dict(window_ms=1000, video_kbps=950, framesDecoded=49,
                           framesReceived=49, max_frame_bytes=24000,
                           sent_frames=49, freezeCount=0) for _ in range(5)]
        self.media[3]["rate_exposure"] = dict(block=1, valid=1, span_ms=4000,
                                               mean_kbps=950.0, low=1, decoded_fps=49.0,
                                               freezes=0, low_smooth=1)

    def wake(self):
        return wake_evidence(self.sample, self.trace, True)

    def test_late_is_correlated_but_stays_late(self):
        before = copy.deepcopy(self.sample)
        r = self.wake()
        self.assertEqual((r["delivery"], r["delta_ms"], r["after_done_ms"]), ("matched", 1, 49))
        self.assertEqual(self.sample, before)

    def test_incomplete(self):
        for key, value in (("pending", {}), ("events", []), ("dropped", True), ("dropped", 1)):
            self.assertEqual(wake_evidence(self.sample, dict(self.trace, **{key: value}), True)["delivery"],
                             "missing")

    def test_observations_missing(self):
        for key, value in (("firstMs", False), ("secondMs", 180), ("doneMs", None), ("reason", "expired")):
            trace = copy.deepcopy(self.trace)
            trace["events"][0][key] = value
            self.assertEqual(wake_evidence(self.sample, trace, True)["delivery"], "missing")

    def test_cross_wake(self):
        self.sample *= 2
        self.assertEqual(self.wake()["delivery"], "missing")

    def test_drift(self):
        self.sample[0]["secondMs"] += 10
        self.assertEqual(self.wake()["delivery"], "matched")
        self.sample[0]["secondMs"] += 1
        self.assertEqual(self.wake()["delivery"], "mismatch")

    def test_delta_integrity(self):
        self.trace["events"][0]["firstMinusDoneMs"] = -49
        self.assertEqual(self.wake()["delivery"], "mismatch")

    def test_disabled(self):
        self.assertEqual(wake_evidence(self.sample, None, False)["delivery"], "off")
        self.assertEqual(wake_evidence(self.sample, self.trace, False)["delivery"], "unexpected")
        self.assertEqual(rate_evidence(self.media[:3], False)["exposure"], "off")
        self.assertEqual(rate_evidence(self.media, False)["exposure"], "unexpected")

    def test_matches_with_partial(self):
        before = copy.deepcopy(self.media)
        r = rate_evidence(self.media, True)
        self.assertEqual((r["exposure"], r["low_smooth"], r["partial"]), ("matched", 1, 1))
        self.assertEqual(self.media, before)

    def test_wrong_window(self):
        self.media[4]["rate_exposure"] = self.media[3].pop("rate_exposure")
        self.assertEqual(rate_evidence(self.media, True)["mismatches"], 2)

    def test_counter_reuse(self):
        self.assertEqual(rate_evidence(self.media[:4]*2, True)["exposure"], "mismatch")

    def test_bool_counter(self):
        self.media[3]["rate_exposure"]["low"] = True
        self.assertEqual(rate_evidence(self.media, True)["exposure"], "mismatch")

    def test_partial_and_no_sender(self):
        self.media[0]["sent_frames"] = 0
        self.media[3]["rate_exposure"] = dict(block=1, valid=0)
        self.assertEqual(rate_evidence(self.media, True)["valid"], 0)
        for rows in (self.media, self.media[:2], [], None, [5]):
            self.assertEqual(rate_evidence(rows, True)["exposure"], "missing")


class ReceiverPlan(unittest.TestCase):
    def setUp(self):
        self.attempt = dict(mode="ordinary", build="fixture", variant="b4slice",
                            stats=dict(meter_arm="instrument", meter_active=True),
                            result=dict(transport=dict(slice_tcp=True, trial="b3",
                                                       playout_meter=True, wake_delivery=True)),
                            meter_arm="instrument")
        self.slot = dict(mode="ordinary", build="fixture", config="b4slice", slice_tcp="1",
                         yield_repeats="0", tx_trace="0", arm="B", meter_arm="instrument",
                         meter="playout_meter", feature="wake_delivery")

    def matches(self):
        return matches_plan(self.attempt, self.slot)

    def test_exact_switch(self):
        self.assertTrue(self.matches())
        self.attempt["stats"]["meter_active"] = 1
        self.assertFalse(self.matches())

    def test_wrong_arm(self):
        self.slot["arm"] = "A"
        self.assertFalse(self.matches())

    def test_on_control(self):
        self.slot.update(arm="A", meter_arm="control")
        self.attempt["meter_arm"] = self.attempt["stats"]["meter_arm"] = "control"
        self.assertFalse(self.matches())
        del self.attempt["result"]["transport"]["wake_delivery"]
        self.assertTrue(self.matches())

    def test_meter_disabled(self):
        del self.attempt["result"]["transport"]["playout_meter"]
        self.assertFalse(self.matches())

    def test_rate_only(self):
        self.slot.update(meter="rate_meter", feature="rate_exposure")
        self.assertFalse(self.matches())
        self.attempt["result"]["transport"] = dict(slice_tcp=True, trial="b3",
                                                   rate_meter=True, rate_exposure=True)
        self.assertTrue(self.matches())

    def test_no_auxiliary_experiments(self):
        for key in ("rate_meter", "rate_exposure", "send_time", "repair_budget", "frame_pairs"):
            t = self.attempt["result"]["transport"]
            t[key] = True
            self.assertFalse(self.matches())
            del t[key]

    def test_no_unregistered_feature(self):
        for section in (self.attempt, self.attempt["stats"], self.slot):
            del section["meter_arm"]
        self.assertFalse(self.matches())
        del self.slot["feature"]
        del self.slot["meter"]
        self.attempt["result"]["transport"].pop("playout_meter")
        self.assertFalse(self.matches())


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.source = tempfile.TemporaryDirectory()
        self.addCleanup(self.source.cleanup)
        self.root = Path(self.source.name)
        self.slot = dict(mode="ordinary", build="fixture", config="b4slice", slice_tcp="1",
                         yield_repeats="0", tx_trace="0", arm="B", meter_arm="instrument",
                         meter="playout_meter", feature="wake_delivery")
        self.wake = dict(firstMs=155, secondMs=173, doneMs=321)
        self.diagnostic = dict(pending=None, dropped=0, events=[
            dict(self.wake, reason="observed", firstMinusDoneMs=-166)])
        self.attempt = dict(mode="ordinary", build="fixture", variant="b4slice",
                            stats=dict(meter_arm="instrument", meter_active=True,
                                       media=[dict(playout_sequence=1)]),
                            result=dict(transport=dict(slice_tcp=True, trial="b3",
                                                       playout_meter=True, wake_delivery=True),
                                        probe=dict(wakeTrace=[self.wake]), delivery=self.diagnostic),
                            meter_arm="instrument", key="111111111111")

    def test_register(self):
        path = self.root / "plan.csv"
        path.write_text("slot,feature\nT00,wake_delivery\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Unregistered"):
            registered(self.root, path)

    def test_intersection(self):
        self.assertEqual(assess(self.root, self.slot, self.attempt)["observer_ok"], 1)
        self.attempt["stats"]["media"] = []
        row = assess(self.root, self.slot, self.attempt)
        self.assertEqual((row["observer_delivery"], row["observer_ok"]), ("matched", 0))

    def test_partial_cannot_pass(self):
        self.attempt.pop("result")
        path = self.root / "111111111111-ordinary.partial"
        path.write_text(json.dumps(dict(wakes=[self.wake], delivery=self.diagnostic)), encoding="utf-8")
        row = assess(self.root, self.slot, self.attempt)
        self.assertEqual((row["observer_delivery"], row["observer_ok"]), ("matched", 0))

    def test_zero_freeze_missing_not_smooth(self):
        self.slot.update(meter="rate_meter", feature="rate_exposure")
        self.attempt["result"] = dict(transport=dict(slice_tcp=True, trial="b3",
                                                     rate_meter=True, rate_exposure=True))
        readings = [dict(window_ms=1000, video_kbps=500, framesDecoded=50,
                         framesReceived=50, max_frame_bytes=1440,
                         sent_frames=50) for _ in range(4)]
        self.attempt["stats"]["media"] = readings
        readings[-1]["rate_exposure"] = dict(block=1, valid=1, span_ms=4000,
                                              mean_kbps=500.0, low=1, decoded_fps=50.0)
        row = assess(self.root, self.slot, self.attempt)
        self.assertEqual((row["observer_ok"], row["observer_low"], row["observer_low_smooth"]), (1, 1, 0))
        readings[-1]["rate_exposure"].update(freezes=0, low_smooth=1)
        self.assertEqual(assess(self.root, self.slot, self.attempt)["observer_ok"], 0)


if __name__ == "__main__":
    unittest.main()
