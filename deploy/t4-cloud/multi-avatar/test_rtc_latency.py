import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rtc_latency import MODEL, distribution, export, inspect, measure, summarize


def run(slot="X01", **kw):
    return dict(dict(run=slot, slot=slot, mode="ordinary", arm="A", status="ok", parallel="0",
                     questions=6, model=MODEL, protocol="udp", ice="prflx", relay="",
                     route_ok="1", overflow="0"), **kw)


def script(n=6, slot="X01"):
    return [dict(run=slot, turn=i, firstMs=1800+i, asrMs=725, modelMs=675, renderMs=210,
                 browserMs=190+i, stop_to_created_ms=140, created_to_pcm_ms=535, stop_to_pcm_ms=675)
            for i in range(1,n+1)]


def voice():
    return dict(run="X01", server_index=1, requests="first_pcm", playback="playing",
                browser="browser", tail_to_reply_ms=1801, tail_to_stop_ms=725,
                play_notice_to_sound_ms=191, pcm_to_play_ms=209.82,
                created_arrival_ms=140, pcm_arrival_ms=675, signal_to_pcm_ms=535,
                clock_delta_ms=18, loop_lag_ms=3.2, pcm_queue_ms=.5)


class TimingTest(unittest.TestCase):
    def test_time_domains_kept_separate_even_for_outliers(self):
        t = script()[0]
        t["firstMs"] = 3000
        data = measure(t, None)
        self.assertEqual((data["residual"], data["model"], data["over3s"]), (1199,675,1))
        t.update(firstMs=1771)
        self.assertFalse(measure(t,None)["residual_over30"])
        t.update(firstMs=1770)
        self.assertTrue(measure(t,None)["residual_over30"])
        t.update(firstMs=1585, browserMs=-25)
        self.assertEqual(measure(t,None)["residual"], 0)

    def test_trace_coverage_and_clock_disagreement(self):
        rows, items, pairs = inspect("b", [run()], script(), [voice(), dict(voice(),server_index=7)])
        self.assertEqual((rows[0]["trace_links"], rows[0]["server_only"],
                          rows[0]["missing_traces"]), (1,1,5))
        self.assertEqual(items[0]["trace"], "ok")
        self.assertIsNone(items[1]["clock"])
        self.assertEqual(measure(script()[0], dict(voice(), clock_delta_ms=""))["trace"], "partial")
        for override in (dict(tail_to_reply_ms=2000), dict(signal_to_pcm_ms=534), dict(playback=""),
                         dict(tail_to_stop_ms=710), dict(pcm_to_play_ms=211)):
            with self.assertRaises(ValueError):
                measure(script()[0], dict(voice(), **override))

    def test_malformed_inputs(self):
        for override in (dict(firstMs=None), dict(modelMs="nan"), dict(renderMs=float("inf")),
                         dict(modelMs=688), dict(asrMs=-1), dict(stop_to_pcm_ms=669)):
            with self.assertRaises(ValueError):
                measure(dict(script()[0], **override),None)
        for samples, signals in ((script()[1:],[]), (script(0),[]), (script(5)+script(1),[]),
                                 (script(),[voice(),voice()]), (script(),[dict(voice(),run="wrong")])):
            with self.assertRaises(ValueError):
                inspect("a", [run()], samples, signals)
        for req in ([run(model="different")], [run("bad slot")], [run(), run()]):
            with self.assertRaises(ValueError):
                inspect("a", req, script(), [])

    def test_first_against_fourth_keeps_sign_and_order(self):
        script1 = script()
        script1[0].update(firstMs=3100)
        rows, details, pairs = inspect("a",[run()],list(reversed(script1)),[])
        self.assertEqual([(i["sound"], i["clean"]) for i in pairs], [(1296,0),(-3,1),(-3,1)])
        self.assertEqual(pairs[0]["residual"],1299)
        self.assertEqual(distribution(range(1,21)),(10.5,19))
        stats = summarize(details,pairs)
        self.assertEqual([i["count"] for i in stats], [1,5,1,1,1])
        self.assertEqual(stats[0]["over3s"],1)
        self.assertEqual(stats[2]["slower"],1)

    def test_no_claim_from_missing_arms_or_different_sequences(self):
        for attrs in (dict(ice="relay"),dict(ice=""),dict(protocol="tcp"),dict(relay="udp"),
                      dict(status="review"),dict(mode="edge"),dict(overflow="1"),
                      dict(parallel="1"),dict(route_ok="0")):
            self.assertFalse(inspect("b", [run(**attrs)], script(), [])[2])
        for mode in ("idle","extended"):
            self.assertEqual(len(inspect("b", [run(mode=mode)], script(), [])[2]),3)
        rows, samples, matches = inspect("b", [run(questions="",status="review")], [], [voice()])
        self.assertEqual((len(rows),rows[0]["server_only"],samples,matches),(1,1,[],[]))
        self.assertFalse(inspect("b", [run(questions=3)], script(3), [])[2])

    def test_export_is_whitelisted_and_refuses_overwrite(self):
        with TemporaryDirectory() as tmp:
            folder, out = Path(tmp)/"b1", Path(tmp)/"review"
            folder.mkdir()
            for kind, data in (("runs",[run(body="do-not-include")]),("turns",script())):
                with (folder/("avatar-engine-rtc-"+kind+".csv")).open("w",newline="") as fp:
                    w = csv.DictWriter(fp, fieldnames=data[0])
                    w.writeheader()
                    w.writerows(data)
            self.assertEqual([len(x) for x in export([folder],out)],[1,6,3,5])
            self.assertEqual(len(list(out.glob("*.csv"))),4)
            self.assertFalse(any("do-not-include" in f.read_text() for f in out.glob("*.csv")))
            with self.assertRaises(FileExistsError):
                export([folder],out)
            with self.assertRaises(ValueError):
                export([folder,folder],out)
