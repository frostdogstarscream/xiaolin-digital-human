import unittest

from rtc_trial_startup import measure, tcp_start


class EarlyNetwork(unittest.TestCase):
    def setUp(self):
        self.tcp = [dict(ms=n*400,bytes_sent=b) for n,b in enumerate([20,40000,440000,840000])]
        self.run = dict(run='x',slot='T01',block='1',mode='calibrated',status='ok',arm='A')

    def test_keep_initial_anchor_and_exact_time(self):
        self.assertEqual(tcp_start(self.tcp),dict(tcp_ms=800,tcp_bytes=800000,tcp_mbps=8))
        for data in ([], self.tcp[:3], self.tcp[:2]+self.tcp[3:],
                     self.tcp[:2]+[dict(ms=800,bytes_sent=22)]+self.tcp[3:],
                     self.tcp[:2]+[dict(ms=8888,bytes_sent=440000)]+self.tcp):
            self.assertIsNone(tcp_start(data)['tcp_mbps'])

    def test_only_attribute_verified_flows_keep_missing_separate(self):
        media = [dict(initial_video_bytes=99,initial_video_frames=45,freeze_ms=0) for _ in range(6)]
        r = measure(self.run,media,self.tcp,[])
        self.assertIsNone(r['tcp_mbps'])
        self.assertIsNone(r['startup_rtp_bytes'])
        self.assertEqual(r['early_freeze_ms'],0)
        self.assertIsNone(r['later_freeze_ms'])
        self.assertIsNone(r['first_ms'])
        self.run['tcp_reason']='consistent'
        media.extend([dict(initial_video_bytes=110,initial_video_frames=50,freeze_ms=180)]*2)
        r = measure(self.run,media,self.tcp,[dict(turn='1',firstMs=2300,browserMs=440)])
        self.assertEqual((r['first_ms'],r['browser_ms'],r['tcp_mbps']),(2300,440,8))
        self.assertEqual((r['startup_rtp_bytes'],r['later_freeze_ms']),(110,360))
