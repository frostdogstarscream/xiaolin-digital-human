import copy
from pathlib import Path
import unittest

from rtc_path_trial_audit import CASES, inspect, schedule
from test_rtc_relay_audit import trace


def recording(case, enabled):
    held = case == "held" and enabled
    kind = ("stay" if held else "rollback") if case == "held" else case
    rows = trace(kind)
    rows[2]["lastFrameMs"] = 100000 if held else 65190
    events = []
    for x in rows:
        x.update(data=False, proofBound=enabled)
        events.append(x)
        if not enabled or not x["probe"] or x["tier"] != 1:
            continue
        if held or case == "direct":
            start = x["closedMs"] + 2
            events.append(dict(tier=2 if held else 1, probe=True, ms=start, data=True,
                               closedMs=start+(2500 if held else 90), waiting=True, idleClose=True,
                               proofBound=True))
            if held:
                events[-1]["allocatedMs"]=start+40
    for e in events:
        if not e["probe"] or not enabled:
            continue
        if e["data"] or e["tier"] == 2:
            e.update(data=True, liveStart=True, liveEnd=True, answerMs=e["ms"]+30,
                     accepted=not held, reason="timeout" if held else "confirmed", proofMs=e["closedMs"])
            if held:
                e["held"]=True
            else:
                e.update(checkedMs=e["ms"]+80, twoWay=True)
    return events


class ProofAuditTests(unittest.TestCase):
    def test_diagnostic_and_pairs(self):
        doc = Path(__file__).resolve().parents[3] / "docs"
        data = schedule(doc / "avatar-engine-rtc-b473-locked.csv")
        self.assertEqual(len(data),53)
        self.assertEqual("".join(r["arm"] for r in data[:5]),"BBABB")
        for case in CASES:
            paired = [p for p in data[5:] if p["case"] == case]
            self.assertEqual("".join(p["arm"] for p in paired),"ABBA"*3)
            self.assertTrue(all(p["path_proof"] == str(int(p["arm"]=="B")) for p in paired))
        with self.assertRaises(ValueError):
            schedule(doc / "avatar-engine-rtc-b416-locked.csv")

    def test_all_sequences(self):
        for case in CASES:
            for on in (True, False):
                with self.subTest(case=case, enabled=on):
                    v=inspect(recording(case,on), case, on)
                    self.assertFalse(v["issues"], v)
                    self.assertEqual(v["checked"], 2 if on and case!="held" else 0)
                    self.assertEqual(v["retained"], int(on and case=="held"))
                    self.assertEqual(v["presentation_gap_ms"] is None, bool(v["retained"]))
                    self.assertEqual(v["final_route"], {"direct":"prflx","recover":"udp"}.get(case,"tcp"))

    def test_reject_partial_or_stale_proof(self):
        base = recording("recover", True)
        for k,v in (("accepted",False),("twoWay",False),("answerMs",0),("reason","unknown"),
                    ("proofMs",100000),("checkedMs",100000),("idleClose",False),("proofBound",False),
                    ("waiting",False),("liveStart",False),("liveEnd",False),("data",1),("held",False)):
            rows = copy.deepcopy(base)
            next(e for e in rows if e["data"])[k] = v
            with self.subTest(key=k):
                self.assertTrue(inspect(rows,"recover",True)["issues"])
        self.assertTrue(inspect(base,"recover",False)["issues"])
        self.assertTrue(inspect(None,"recover",True)["issues"])
        self.assertTrue(inspect(base[:-1],"recover",True)["issues"])

    def test_held_needs_both_real_allocations_and_original_playback(self):
        for k,v in (("allocatedMs",None),("reason","cancelled"),("held",False),("twoWay",True),
                    ("checkedMs",40),("accepted",True),("closedMs",35321)):
            rows=recording("held",True)
            next(e for e in rows if e["data"])[k]=v
            with self.subTest(key=k):
                self.assertTrue(inspect(rows,"held",True)["issues"])
        frozen=recording("held",True)
        frozen[2]["lastFrameMs"]=55000
        self.assertTrue(inspect(frozen,"held",True)["issues"])


if __name__=="__main__":
    unittest.main()
