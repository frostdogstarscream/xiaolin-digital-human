import unittest
from compare_voice_trials import compare


class VoiceWindows(unittest.TestCase):
    def setUp(self):
        self.rows = [
            dict(block=1,window=i,arm=arm,build=arm,run=str(i),scenario="ordinary",status="ok",
                 size="1080x1920",route_ok="1",transport="udp",browser="edge",nic="wlan",ice="prflx",
                 test_code="same",clip=clip,model="m",entry="6445",parallel="0",turn=j,first_ms=2000 if arm=="A" else 2040,
                 asr_ms=1000,model_ms=520,render_ms=300,browser_ms=180)
            for i,arm in enumerate("ABBA",1)
            for j,clip in enumerate(("year","team","listen")*2,1)
        ]

    def test_report_and_long_tail_warning(self):
        stats=compare(self.rows)
        self.assertEqual(stats["change_percent"]["median"],2)
        self.assertFalse(stats["review_latency"])
        self.rows[6]["first_ms"]=2400
        self.assertTrue(compare(self.rows)["review_latency"])

    def test_reject_mixed_or_incomplete_windows(self):
        for k,v in (("nic","changed"),("build","other"),("turn",7),("arm","B"),("model","other"),("entry","other"),
                    ("test_code","changed"),("route_ok","0"),("status","failed"),("run","4")):
            with self.subTest(k=k),self.assertRaises(ValueError):
                compare([{**self.rows[0],k:v}, *self.rows[1:]])
        with self.assertRaises(ValueError):
            compare(self.rows[1:])

    def test_flag_concurrent_or_suspect_windows_even_if_latency_is_low(self):
        rows = [dict(r, block=b, run=f"{b}-{r['run']}") for b in range(1, 4) for r in self.rows]
        self.assertFalse(compare(rows)["exploratory_only"])
        for row in rows[:6]:
            row["parallel"] = "1"
        self.assertTrue(compare(rows)["exploratory_only"])
        for row in rows[6:12]:
            row["status"] = "short-input"
        with self.assertRaises(ValueError):
            compare(rows)
        stats = compare(rows, include_short=True)
        self.assertEqual(stats["short_windows"], {"A": 0, "B": 1})
        self.assertEqual(stats["concurrent_windows"], {"A": 1, "B": 0})
        self.assertEqual(stats["metrics"]["first_ms"]["B"]["n"], 36)

    def test_reject_unknown_or_inconsistent_concurrency(self):
        for value in ("", "1"):
            with self.assertRaises(ValueError):
                compare([{**self.rows[0], "parallel": value}, *self.rows[1:]])
