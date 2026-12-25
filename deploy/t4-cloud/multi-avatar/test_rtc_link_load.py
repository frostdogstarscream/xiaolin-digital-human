from pathlib import Path
import json
import tempfile
import unittest

from rtc_link_load import measure,export


def pair():
    w=dict(key="d90e372efc10",mode="ordinary",variant="b4rates",build="abc",entry=6445,
           elapsed=10.,route=[12,12],parallel=False,returncode=0,nic={"WLAN":5000000},
           result=dict(seconds=8,videoBytes=1800000,audioBytes=200000,text="secret"))
    r=dict(run=w["key"]+"-ordinary",slot="K03",build="abc",mode="ordinary",config="b4rates",
           status="ok",ice="prflx",protocol="udp",route_ok=1,peer_stable=1,route_before=12,
           route_after=12,video_bytes=1800000,audio_bytes=200000,rx_bytes=5000000)
    return r,w


class LinkLoad(unittest.TestCase):
    def test_common_duration_for_all_three_rates(self):
        r,w=pair()
        row=measure(r,w)
        self.assertEqual((row["adapter_mbps"],row["media_mbps"],row["residual_mbps"]),(4,1.6,2.4))
        self.assertEqual(row["residual_bytes"],3000000)

    def test_smaller_counter_is_not_zero(self):
        r,w=pair()
        r["rx_bytes"]=w["nic"]["WLAN"]=10000
        self.assertEqual(measure(r,w)["outcome"],"counter_mismatch")
        self.assertIsNone(measure(r,w)["residual_mbps"])

    def test_only_verified_direct_legs(self):
        r,w=pair()
        for arg in [dict(ice="relay"),dict(route_ok=0),dict(route_after=9),dict(peer_stable=0),
                    dict(rx_bytes=1),dict(status="late")]:
            self.assertIsNone(measure(dict(r,**arg),w)["adapter_mbps"])
        for arg in [dict(elapsed=float("nan")),dict(elapsed=7),dict(result=None),
                    dict(nic={}),dict(returncode=1),dict(parallel=True)]:
            self.assertIsNone(measure(r,dict(w,**arg))["media_mbps"])

    def test_pair_identity_and_private_data(self):
        r,w=pair()
        for arg in [dict(slot="free"),dict(run="other"),dict(config="other"),dict(build="other")]:
            with self.assertRaises(ValueError):
                measure(dict(r,**arg),w)
        with tempfile.TemporaryDirectory() as folder:
            src=Path(folder)
            (src/"ab.jsonl").write_text(json.dumps(w)+"\n",encoding="utf8")
            export(src,dict(runs=[r]),src/"sample.csv")
            self.assertNotIn("secret",(src/"sample.csv").read_text(encoding="utf8"))
            with self.assertRaises(ValueError):
                export(src,dict(runs=[]),src/"missing.csv")
            (src/"ab.jsonl").write_text((json.dumps(w)+"\n")*2,encoding="utf8")
            with self.assertRaises(ValueError):
                export(src,dict(runs=[r,r]),src/"duplicate.csv")
