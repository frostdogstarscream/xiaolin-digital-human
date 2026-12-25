from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import rtc_ingress_timeline as m


def sample(i,t):
    return [i,1,t,t+4,t+1,t+1,25,30,1000,500,100,99,1,3,-1,0,2,542,120,3,1]


def series(n=120):
    return dict(version=1,period=60,busy=0,errors=0,hidden=0,missing=0,changed=0,
                overflow=0,pending=0,rows=[sample(i+1,1000+i*60) for i in range(n)])


def pair(steps=1):
    return [dict(frame=10,presentation_ms=1000),dict(frame=10+steps,presentation_ms=1200)]


class TimelineTests(unittest.TestCase):
    def test_packets_vs_completed_frames_vs_decoding(self):
        for j,name in ((8,"packets"),(9,"audio_only"),(10,"assembled"),(11,"decoding"),
                       (12,"no_counter_progress")):
            s=series()
            s["rows"][3][j]+=3
            meta,rows,gaps=m.inspect(s,pair())
            self.assertEqual(meta["scope"],"measured")
            self.assertEqual(gaps[0]["outcome"],name)
            self.assertEqual(gaps[0]["covered_ms"],120)
            self.assertEqual(gaps[0][m.FIELDS[j]],3)
            self.assertEqual(gaps[0]["samples"],3)

    def test_only_complete_intervals_inside_one_frame_step(self):
        s=series()
        # Neither a packet from the left-hand boundary nor the change after
        # presentation is evidence of reception during the stall.
        s["rows"][0][8]-=20
        s["rows"][4][8]+=40
        s["rows"][1][4]=997
        _,_,gaps=m.inspect(s,pair())
        self.assertEqual(gaps[0]["video_packets"],0)
        self.assertEqual(gaps[0]["covered_ms"],60)
        s["rows"][3][3]=1199
        self.assertEqual(m.inspect(s,pair())[2][0]["outcome"],"insufficient")
        self.assertEqual(m.inspect(s,pair(4))[2][0]["outcome"],"missed_callback")

    def test_no_interpolation_across_uncertain_or_reset_intervals(self):
        for k,value,reason in ((11,97,"counter_reset"),(4,1061,"timing"),(4,None,"discontinuous"),
                               (20,0,"discontinuous")):
            s=series()
            s["rows"][2][k]=value
            self.assertEqual(m.inspect(s,pair())[2][0]["outcome"],reason)
        s=series()
        for row in s["rows"][2:]:
            row[1]=2
        meta,_,gaps=m.inspect(s,pair())
        self.assertEqual(meta["scope"],"changed")
        self.assertEqual(gaps[0]["outcome"],"discontinuous")

    def test_signed_loss_unknown_age_and_missing_coverage_stay_separate(self):
        s=series()
        s["rows"][2][14]=-2;s["rows"][3][14]=-2
        s["rows"][2][16]=None;s["rows"][3][6]=None
        _,_,gaps=m.inspect(s,pair())
        self.assertEqual(gaps[0]["video_loss"],-1)
        self.assertIsNone(gaps[0]["freezes"])
        self.assertIsNone(gaps[0]["packet_age_ms"])
        self.assertEqual(m.inspect(None,pair())[0]["scope"],"absent")
        self.assertEqual(m.inspect(series(4),pair())[0]["scope"],"coverage")
        self.assertEqual(m.inspect(dict(series(),errors=1),pair())[0]["scope"],"incomplete")

    def test_identity_and_type_validation(self):
        for k,value in ((0,1),(2,0),(5,5000),(11,-3),(9,"private"),(19,True),(15,.4)):
            s=series()
            s["rows"][2][k]=value
            with self.assertRaises(ValueError):
                m.inspect(s,pair())
        for bad in [dict(series(),address="private"),dict(series(),period=50),
                    dict(series(),rows=[[1]]),dict(series(),overflow=1)]:
            with self.assertRaises(ValueError):
                m.inspect(bad,pair())
        with self.assertRaises(ValueError):
            m.inspect(series(),pair(0))
        frames=pair()
        frames[0]["run"]="different"
        with self.assertRaises(ValueError):
            m.inspect(series(),frames)

    def test_export_independent_of_run_names_and_existing_files(self):
        with TemporaryDirectory() as d:
            path=Path(d)
            frames=[dict(r,run="private") for r in pair()]
            reports,samples,gaps=m.export(path,[(None,frames),(series(),frames)])
            self.assertEqual([r["scope"] for r in reports],["absent","measured"])
            self.assertEqual((samples[0]["index"],len(gaps)),(2,2))
            self.assertTrue(all("private" not in p.read_text("utf8") for p in path.iterdir()))
            with self.assertRaises(FileExistsError):
                m.export(path,[(None,frames)])


if __name__=="__main__":
    unittest.main()
