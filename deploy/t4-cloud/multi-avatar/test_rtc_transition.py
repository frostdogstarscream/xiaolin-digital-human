import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rtc_encode_probe import PairedEncode
from rtc_encode_summary import samples
from rtc_transition_probe import HIGH, LOW, PATHS, TransitionPair, schedule, source
from rtc_transition_summary import assess, export, phases
from test_rtc_efficiency import profile_data


def rendered(name="return80",reverse=False):
    data=profile_data("unchanged")
    data.update(profile=name,reverse=reverse)
    for r in data["pairs"]:
        rate=HIGH if r["arm"]=="A" else schedule(name,r["i"])
        volume=200 if rate==HIGH else 50
        r.update(target=rate,reported=rate,bytes=volume,payload=volume-8,
                 sequence_headers=int(r["i"]==0),mouth_psnr=42 if rate==HIGH else 34)
    return data


class FeedbackReplays(unittest.TestCase):
    def test_replay_compiles_alone(self):
        for name in PATHS:
            for reverse in [False,True]:
                ns={"__name__":"fixture"}
                exec(source(name,reverse),ns)
                self.assertEqual(ns["selected_case"],(name,reverse))
                with self.assertRaises(RuntimeError):
                    ns["replay"](b"",None,name,reverse)
        for args in [("abc",False),("equal",1)]:
            with self.assertRaises(ValueError):
                source(*args)

    def test_rate_before_submission_and_reverse_call_order(self):
        class Fake:
            target_bitrate=HIGH
        def capture(pair,i,_,__):
            for arm,enc,_,_ in pair.codecs:
                pair.rows.append((i,arm,enc.target_bitrate))
        with patch.object(PairedEncode,"observe",capture):
            pair=TransitionPair("return80",True)
            pair.codecs=[(arm,Fake(),None,None) for arm in "BA"]
            for i in range(156):
                pair.observe(i,None,None)
                self.assertEqual(pair.rows[-2:],[(i,"B",LOW if 20<=i<80 else HIGH),(i,"A",HIGH)])
            with self.assertRaises(RuntimeError):
                pair.observe(155,None,None)

    def test_legacy_pair_contract_is_unchanged(self):
        data=rendered()
        with self.assertRaises(ValueError):
            samples(data)
        self.assertEqual(phases("frame118"),dict(before=(0,118),low=(118,156)))
        self.assertEqual(schedule("sustained",155),LOW)
        for name in PATHS:
            rows,result=assess(rendered(name),name)
            self.assertEqual(len(rows),312)
            self.assertFalse(result["segments"]["before"]["issues"])
            if name!="equal":
                self.assertEqual(result["segments"]["low"]["issues"],["mouth_psnr"])
                self.assertEqual(result["segments"]["low"]["mouth_psnr"]["median"],-8)

    def test_recovery_must_be_sustained(self):
        x=rendered()
        _,a=assess(x,"return80")
        self.assertEqual(a["recovery"]["first_end_ms"],200)
        self.assertEqual(a["recovery"]["stable_end_ms"],200)
        x["pairs"][2*96+1]["mouth_psnr"]=20
        _,b=assess(x,"return80")
        self.assertEqual(b["recovery"]["first_end_ms"],200)
        self.assertEqual(b["recovery"]["stable_end_ms"],540)
        x["pairs"][-1]["mouth_psnr"]=30
        _,c=assess(x,"return80")
        self.assertIsNone(c["recovery"]["stable_end_ms"])
        self.assertEqual(c["recovery"]["observed_ms"],1520)

    def test_bad_order_missing_header_or_payload(self):
        for i,k,v in [(1,"sequence_headers",0),(3,"arm","A"),(250,"payload",10),
                      (41,"target",HIGH),(45,"source_motion",28),(10,"encode_us",0)]:
            data=rendered()
            data["pairs"][i][k]=v
            with self.assertRaises(ValueError):
                assess(data,"return80")
        with self.assertRaises(ValueError):
            assess(rendered(),"return80",True)

    def test_only_numeric_measurements_and_known_tags_exported(self):
        with tempfile.TemporaryDirectory() as folder:
            src=Path(folder)/"raw.json"
            dest=Path(folder)/"out"
            x=rendered("frame118",True)
            x["pairs"][237]["reported"]=HIGH
            src.write_text(json.dumps(x),encoding="utf8")
            report=export(src,dest,"frame118",True)
            self.assertEqual(report["segments"]["low"]["B"]["context_mismatches"],1)
            for file in dest.iterdir():
                self.assertNotIn("unsafe",file.read_text("utf8"))
                self.assertNotIn("redact this",file.read_text("utf8"))


if __name__=="__main__":
    unittest.main()
