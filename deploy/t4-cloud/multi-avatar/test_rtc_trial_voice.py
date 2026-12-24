import json
from pathlib import Path
import tempfile
import unittest

from rtc_trial_voice import export_voice, voice_snapshot, VOICE_LIMIT


class VoiceSummary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dir = self.root / "timing"
        self.dir.mkdir()
        self.release = "aa11223344ff"

    def write(self, filename, **data):
        row = dict(turn_id="local-private-identifier", release_id=self.release, source="voice",
                   transcript="private", text="private", trouble="private", loose_metric=17348)
        row.update(data)
        with (self.dir / (filename + ".jsonl")).open("ab") as f:
            f.write(json.dumps(row).encode()+b"\n")

    def test_join_without_turn_ids_unknown_counts_or_text(self):
        self.write("requests", phase="first_pcm", endpoint_path="hold", pcm_arrival_ms=1268.4)
        self.write("playback", phase="playing", stop_to_play_ms=1942)
        self.write("browser", phase="browser", play_notice_to_sound_ms=-14)
        self.write("browser", phase="browser", play_notice_to_sound_ms=2048)
        self.write("requests", phase="private", endpoint_path="private",
                   vad_ms="private", elapsed_ms=float("nan"), turn_id="private", loop_lag_ms=True)
        self.write("requests", phase="completed", source="text")
        self.write("requests", phase="first_pcm", release_id="000000000000")
        out = voice_snapshot(self.root, self.release, dict(lifecycle={
            "unknown_private": 72, "pause_probe_hold": 2, "closed": False}))
        self.assertNotIn("private", json.dumps(out, allow_nan=False))
        self.assertNotIn(self.release, str(out))
        self.assertEqual(out["duplicate"], 1)
        self.assertEqual(out["lifecycle"], dict(pause_probe_hold=2))
        self.assertEqual(out["rows"], [
            dict(index=1, endpoint_path="hold", requests="first_pcm", pcm_arrival_ms=1268.4,
                 playback="playing", stop_to_play_ms=1942, browser="browser", play_notice_to_sound_ms=-14),
            dict(index=2, requests="other")])

    def test_interrupted_and_pass_are_not_missing_data(self):
        self.write("requests", phase="interrupted_voice", endpoint_path="pass")
        out = voice_snapshot(self.root, self.release, {})
        self.assertEqual(out["rows"], [
            dict(index=1, requests="interrupted_voice", endpoint_path="pass")])
        self.assertNotIn("private", json.dumps(out))

    def test_incomplete_trace_corrupt_data_and_limits(self):
        with self.assertRaises(ValueError):
            voice_snapshot(self.root, "", {})
        self.assertFalse(voice_snapshot(self.root, self.release, {})["rows"])
        (self.dir / "requests.jsonl").write_bytes(b'{"missing":\n'+b'a'*66000+b'\n')
        self.write("requests", turn_id=None)
        self.write("requests", phase="interrupted")
        out = voice_snapshot(self.root, self.release, {})
        self.assertEqual(out["invalid"], 3)
        self.assertEqual(out["rows"], [dict(index=1, requests="interrupted")])
        for i in range(VOICE_LIMIT+1):
            self.write("browser", turn_id=str(i), phase="browser")
        out = voice_snapshot(self.root, self.release, {})
        self.assertTrue(out["overflow"])
        self.assertEqual(len(out["rows"]), VOICE_LIMIT)

    def test_export_never_pairs_partial_arrays_and_filters_untrusted_keys(self):
        tables = {}
        export_voice(tables, "sample", dict(
            stats=dict(voice=dict(lifecycle={"private":1, "pause_probe_hold":2},
                                  rows=[dict(index=1, requests="private", private=94)])),
            result=dict(idleChecks=[dict(seconds=45, lost=0, private=1)], shortInputs=[{"clip":"private"}],
                        interruptMs=[1000,1500], probe=dict(residualMs=[100]))))
        self.assertNotIn("private", str(tables))
        self.assertEqual(tables["voice_checks"][0]["residual_ms_count"], 1)
        self.assertEqual(tables["voice_checks"][0]["short_inputs"], 1)
        self.assertEqual(tables["interrupt"][1]["start_to_notice_ms"], 1500)
        self.assertNotIn("residual_ms", tables["interrupt"][0])
        self.assertIsNone(tables["idle"][0]["decoded"])
        self.assertEqual(tables["idle"][0]["lost"], 0)

    def test_only_verified_pause_policy_can_be_compared(self):
        from rtc_trial_dataset import matches_plan
        slot = dict(mode="gap800", build="fixed", tx_trace="0", yield_repeats="0",
                    config="b4pause", pause_guard="1", small_tcp="0", slice_tcp="1")
        a = dict(mode="gap800", variant="b4pause", build="fixed",
                 result=dict(transport=dict(trial="b3",slice_tcp=True)))
        self.assertFalse(matches_plan(a, slot))
        stats = dict(pause_switch=True, vad=600, kiosk=True, barge=False)
        a["stats"] = stats
        self.assertTrue(matches_plan(a, slot))
        for field in ("small_tcp", "slice_tcp", "pause_guard"):
            self.assertFalse(matches_plan(a, dict(slot, **{field:str(1-int(slot[field]))})))
        for item in (dict(pause_switch=False), dict(vad=300), dict(kiosk=False), dict(barge=True)):
            self.assertFalse(matches_plan(dict(a, stats=dict(stats, **item)), slot))
        guarded = dict(slot, config="b4margin", pause_margin="1")
        b = dict(a, variant="b4margin", stats=dict(stats, margin_switch=True))
        self.assertFalse(matches_plan(b, guarded))
        b["stats"]["voice"] = dict(lifecycle=dict(pause_margin_enabled=1))
        self.assertTrue(matches_plan(b, guarded))
        self.assertFalse(matches_plan(b, slot))
        self.assertFalse(matches_plan(b, dict(guarded, pause_margin="0")))
        early = dict(guarded,config="b4early",pause_early="1")
        c = dict(b,variant="b4early",stats=dict(b["stats"],early_switch=True))
        self.assertFalse(matches_plan(c, early))
        c["stats"]["voice"] = dict(lifecycle=dict(pause_margin_enabled=1,pause_early_enabled=1))
        self.assertTrue(matches_plan(c, early))
        self.assertFalse(matches_plan(c, dict(early, pause_early="0")))
        self.assertFalse(matches_plan(dict(c,stats=dict(c["stats"], early_switch=False)),early))
        self.assertFalse(matches_plan(dict(b,stats=dict(c["stats"], early_switch=False)),guarded))
        grace = dict(early, config="b4grace", pause_grace="1")
        probe = dict(c, variant="b4grace", stats=dict(c["stats"], grace_switch=True))
        self.assertFalse(matches_plan(probe, grace))
        probe["stats"]["voice"] = dict(lifecycle=dict(pause_margin_enabled=1,pause_early_enabled=1,
                                                       pause_grace_enabled=1))
        self.assertTrue(matches_plan(probe, grace))
        self.assertFalse(matches_plan(probe, dict(grace,pause_grace="0")))
        self.assertFalse(matches_plan(dict(probe,stats=dict(probe["stats"],grace_switch=False)), grace))
        control = dict(c,stats=dict(c["stats"],grace_switch=False))
        self.assertTrue(matches_plan(control, dict(early,pause_grace="0")))
        self.assertFalse(matches_plan(control, early))
        self.assertFalse(matches_plan(c,dict(early,pause_grace="0")))


if __name__ == "__main__":
    unittest.main()
