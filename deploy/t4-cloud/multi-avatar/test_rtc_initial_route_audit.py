import csv
from pathlib import Path
import unittest

import rtc_initial_route_audit as m
from compare_rtc_trials import verify_switch


def sample(early=1, route=3, **mods):
    applied = int(early and route == 3)
    item = dict(route_id=route, initial_route=route, initial_early=early, initial_applied=applied,
                initial_report_frames=7, sent_frames=56, tcp_sliced_frames=44*applied,
                nack_requests=14, history_misses=2)
    return {**item, **mods}


class InitialReport(unittest.TestCase):
    def test_locked_runs(self):
        path=Path(__file__).resolve().parents[3]/"docs/avatar-engine-rtc-b4123-locked.csv"
        self.assertEqual(m.voice.sha(path.read_bytes()),m.PLAN)
        rows=list(csv.DictReader(path.read_text("utf8").splitlines()))
        self.assertEqual([r["slot"]for r in rows],[f"C{n:02}"for n in range(70)])
        self.assertEqual(sum(int(r["questions"])for r in rows),252)
        self.assertEqual({r["build"] for r in rows},{"866c437759dc"})
        for k in range(0,10,2):
            self.assertEqual({r["arm"]for r in rows[k:k+2]},set("AB"))
        for k in (10,30,50):
            self.assertEqual({r["mode"]for r in rows[k:k+20]},set(m.ROUTES))
            for j in range(k,k+20,4):
                self.assertEqual(''.join(r["arm"]for r in rows[j:j+4]),'ABBA')
                self.assertEqual(len({r["mode"]for r in rows[j:j+4]}),1)
        for r in rows:
            self.assertEqual(r["initial_mode"],"early" if r["arm"]=="B" else "observe")

    def test_all_paths_and_arms(self):
        for mode, route in m.ROUTES.items():
            for early in (0,1):
                obs = sample(early,route)
                values = m.first_report([obs,dict(obs,tcp_sliced_frames=30 if route==3 else 0)],mode,bool(early))
                self.assertEqual(values["initial_result"],"measured")
                self.assertEqual(values["initial_sliced"],44 if route==3 and early else 0)

    def test_unverified_unused_and_mismatched_stay_separate(self):
        for reason, obs in [
            ("unverified",sample(initial_route=0,initial_applied=0,tcp_sliced_frames=0)),
            ("unused",sample(tcp_sliced_frames=0)),
            ("mismatch",sample(initial_route=2,initial_applied=0,tcp_sliced_frames=0)),
            ("unexpected",sample(initial_applied=0)),
            ("gate",sample(initial_report_frames=40)),
            ("gate",sample(initial_early=0)),
            ("counters",sample(tcp_sliced_frames=50)),
            ("incomplete",sample(initial_report_frames=True))]:
            with self.subTest(reason=reason):
                self.assertEqual(m.first_report([obs],"calibrated",True)["initial_result"],reason)
        self.assertEqual(m.first_report([],"relay",True)["initial_result"],"absent")

    def test_missing_and_changed_windows(self):
        for key in m.FIELDS:
            second=sample()
            second.pop(key)
            self.assertEqual(m.first_report([sample(),second],"relay_tcp",True)["initial_result"],"incomplete")
        for change in [dict(route_id=1),dict(initial_report_frames=5)]:
            r = m.first_report([sample(),sample(**change)],"relay_tcp",True)
            self.assertEqual(r["initial_result"],"changed")
        self.assertEqual(m.first_report([sample(route=1,tcp_sliced_frames=1)],"ordinary",True)
                         ["initial_result"],"counters")

    def test_strict_report(self):
        for early in (0,1):
            info=m.first_report([sample(early)],"calibrated",bool(early))
            row=dict(config="b4slice",mode="calibrated",run="s",slice_enabled="True",small_enabled="False",
                     pause_enabled="False",pause_vad="600",pause_kiosk="True",pause_barge="False",
                     margin_enabled="False",sliced="44",nack_requests="14",missed="2",windows="1",
                     **{k:str(v)for k,v in info.items()})
            verify_switch(row,"initial-route",bool(early))
            for switch, flag in [("repair-budget",bool(early)),("initial-route",not early)]:
                with self.assertRaises(ValueError):
                    verify_switch(row,switch,flag)
            for k,v in [("initial_route","0"),("initial_result","unused"),("initial_report_frames","42"),
                        ("initial_sliced","45"),("initial_requests","15"),("initial_early",""),
                        ("windows","0"),("initial_misses","3"),("repair_budget","limit")]:
                with self.subTest(key=k),self.assertRaises(ValueError):
                    verify_switch({**row,k:v},"initial-route",bool(early))


if __name__ == "__main__":
    unittest.main()
