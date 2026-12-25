from pathlib import Path
import unittest

from rtc_verified_handoff import check_clock, inspect_retirement, intervals, schedule
from test_rtc_path_trial_audit import recording


def sample(case, enabled):
    events = recording(case, True)
    if case != "held":
        old, new = events[2], events[-1]
        old.update(lastPresent=65189, lastCallback=65190, wsNextMs=65410 if enabled else 66700)
        new.update(firstPresent=new["frameMs"]-5, firstCallback=new["frameMs"])
        if enabled:
            old.update(requestCount=1, releaseMs=65199, confirmed=True, ackMs=65409)
    return events


class VerifiedPlanTests(unittest.TestCase):
    def test_diagnostics_and_balanced_directions(self):
        doc = Path(__file__).resolve().parents[3] / "docs"
        rows = schedule(doc / "avatar-engine-rtc-b4105-locked.csv")
        self.assertEqual([p["slot"] for p in rows], [f"Z{i:02d}" for i in range(56)])
        for case in ("recover", "direct", "held", "rollback"):
            self.assertEqual(sorted(p["arm"] for p in rows[:8] if p["case"] == case), ["A","B"])
            blocks = {p["block"] for p in rows[8:] if p["case"] == case}
            self.assertEqual(len(blocks), 3)
            self.assertEqual({"".join(p["arm"] for p in rows if p["block"] == b) for b in blocks},
                             {"ABBA","BAAB"})
        for p in rows:
            self.assertEqual(p["path_proof"], "1")
            self.assertEqual(p["verified_release"], str(int(p["arm"] == "B")))
            self.assertEqual(p["standby_release"], p["verified_release"])

    def test_same_proof_different_retirement(self):
        for case in ("recover", "direct", "held", "rollback"):
            for enabled in (False, True):
                with self.subTest(case=case, enabled=enabled):
                    v = inspect_retirement(sample(case, enabled), case, enabled)
                    self.assertEqual(v["issues"], "")
                    if case == "held":
                        self.assertEqual(v["retained"], 1)
                        self.assertNotIn("retry_ms", v)
                    else:
                        self.assertEqual(v["retry_ms"], 210 if enabled else 1500)
                        self.assertEqual(v["confirmed"], int(enabled))
                        self.assertEqual(v["path_callback_gap_ms"], v["visible_ms"])
                        self.assertNotEqual(v["presentation_gap_ms"], v["visible_ms"])

    def test_proof_and_release_must_both_be_complete(self):
        for key, val in [("requestCount", 2), ("confirmed", False), ("releaseMs", 5200), ("ackMs", 65500)]:
            events = sample("direct", True)
            events[2][key] = val
            self.assertTrue(inspect_retirement(events, "direct", True)["issues"])
        events = sample("direct", True)
        next(e for e in events if e["data"])["twoWay"] = False
        self.assertTrue(inspect_retirement(events, "direct", True)["issues"])
        self.assertTrue(inspect_retirement(sample("rollback", True), "rollback", False)["issues"])
        self.assertTrue(inspect_retirement(sample("rollback", False), "rollback", True)["issues"])
        for case in ("held", "direct"):
            self.assertTrue(inspect_retirement(None, case, True)["issues"])

    def test_held_path_never_sends_an_early_release(self):
        for marker in ("releaseMs", "ackMs", "wsNextMs", "requestCount"):
            e = sample("held", True)
            e[2][marker] = 1
            self.assertIn("unexpected_retirement", inspect_retirement(e,"held",True)["issues"])

    def test_separate_retained_peer_and_invalid_frames(self):
        run = dict(slot="Z05",status="ok",released=True)
        p = dict(slot=run["slot"],case="held",arm="B",phase="diagnostic")
        v = dict(slot=run["slot"],issues="")
        args = ([p], {"runs":[run]}, [v], [{}])
        for count in (1,2):
            f = dict(slot=run["slot"],players=count,evidence="steady")
            row = intervals(*args,[f])[0]
            self.assertEqual(row["interval_status"],"retained" if count == 1 else "unverified")
            self.assertNotIn("present_gap",row)

    def test_clock_does_not_join_failed_middle_attempt(self):
        events = sample("rollback", True)
        cfg = dict(stage="config",start=65500,first=66000,end=66001)
        offer = dict(stage="offer",start=70430,first=70510,end=70515)
        middle = dict(stage="config",start=69900,first=69905,end=69906)
        stale = dict(stage="offer",start=67100,first=67110,end=67111)
        c = check_clock([cfg,stale,middle,offer],events,"rollback")
        self.assertEqual(c["signaling"], "measured")
        self.assertEqual(c["ws_to_config"]+c["config_to_first_byte"]+
                         c["config_body"]+c["config_to_description"], 67000-65410)
        self.assertEqual(c["description_to_offer"]+c["offer_to_first_byte"]+
                         c["offer_body"]+c["answer_to_ready"], 70600-70400)
        for rows in ([cfg,stale], [cfg,offer,offer], [cfg,dict(offer,first=True)], [],
                     [cfg,dict(offer,first=0)], [cfg,dict(offer,extra="")]):
            self.assertNotEqual(check_clock(rows,events,"rollback")["signaling"],"measured")


if __name__ == "__main__":
    unittest.main()
