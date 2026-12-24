import unittest
import copy

from rtc_capacity import budget, envelope, finish, FRAME, PAUSE, PERIOD, TICKS
from rtc_capacity_probe import BUDGET_CASES, source
from rtc_capacity_summary import assess
from test_rtc_efficiency import profile_data
from test_rtc_h264_probe import capabilities


class CapacityTest(unittest.TestCase):
    def test_boundaries_no_credit_for_idle(self):
        self.assertEqual(envelope([FRAME, FRAME]),(20,0))
        self.assertEqual(envelope([2*FRAME, FRAME]),(40,20))
        self.assertEqual(envelope([1, 2*FRAME]),(40,20))
        self.assertEqual(envelope([FRAME],0),(320,300))
        self.assertEqual(envelope([FRAME],20),(20,0))
        self.assertEqual(envelope([FRAME],5980),(300,280))
        self.assertEqual(envelope([FRAME,1],20)[0],(PAUSE+1)/TICKS)
        self.assertEqual(finish(0,(PERIOD-PAUSE)*3,0),3*PERIOD)
        self.assertEqual(finish(0,(PERIOD-PAUSE)*3+1,0),3*PERIOD+PAUSE+1)

    def test_phase_sweep(self):
        b = budget([FRAME]*300)
        self.assertEqual((b["phase_count"], b["over_300ms"]), (300,300))
        # Six seconds of demand can cross a second stall before draining.
        self.assertEqual(envelope([FRAME]*300,20),(620,600))
        self.assertEqual(envelope([FRAME]*300,300),(320,300))
        self.assertEqual((b["kbps"],b["phase_low_ms"],b["phase_high_ms"]), (6000,320,620))
        for args in (([],0),([0],0),([2.5],0),([1],6000),([1],-1)):
            with self.assertRaises(ValueError):
                envelope(*args)

    def test_locked_sources_and_isolated_execution(self):
        for key in BUDGET_CASES:
            ns={"__name__":"probe"}
            exec(source(key,True),ns)
            self.assertEqual(ns["selected_case"],(key,True))
            self.assertEqual(ns["BudgetPair"](key,True).settings,BUDGET_CASES[key])
            with self.assertRaises(RuntimeError):
                ns["paired_capacity"](b"",None,key,True)
        with self.assertRaises(ValueError):
            source("freeform")

    def test_no_admission_by_lower_volume_alone(self):
        data = profile_data("p7weak")
        data.update(profile="main54",delta={})
        for r in data["pairs"]:
            r.update(profile_idc=66 if r["arm"]=="A" else 77, level_idc=42, sequence_headers=int(r["i"]==0))
        caps = capabilities("4d001f")
        rows, results = assess(data,"main54",False,caps)
        self.assertTrue(results["eligible_for_repeat"])
        self.assertEqual(results["capacity"]["B"]["payload"],156*(164-8))
        for change in (dict(profile_idc=66),dict(level_idc=41),dict(sequence_headers=0),dict(nals=100)):
            bad = copy.deepcopy(data)
            bad["pairs"][1].update(change)
            with self.assertRaises(ValueError):
                assess(bad,"main54",False,caps)
        with self.assertRaises(ValueError):
            assess(dict(data,delta={"refs":"3"}),"main54",False,caps)
        with self.assertRaises(ValueError):
            assess(data,"main54",False,capabilities())
        for r in data["pairs"]:
            r["bytes"] = 20000 if r["arm"]=="A" else 16000
        _, results = assess(data,"main54",False,caps)
        self.assertTrue(results["eligible"])
        self.assertFalse(results["within_budget"])
        self.assertFalse(results["eligible_for_repeat"])
        for r in data["pairs"][1::2]:
            r.update(bytes=12500,mouth_psnr=37)
        _, results = assess(data,"main54",False,caps)
        self.assertFalse(results["eligible"])
        self.assertTrue(results["within_budget"])
        self.assertFalse(results["eligible_for_repeat"])
