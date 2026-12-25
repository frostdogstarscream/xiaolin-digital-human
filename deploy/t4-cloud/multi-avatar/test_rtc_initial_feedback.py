import unittest

import rtc_initial_feedback as fb


class FirstReportTest(unittest.TestCase):
    def setUp(self):
        self.plan = dict(mode='calibrated',slot='S1',arm='A',build='test',
                         config='b4slice',model='qwen-audio-3.1-realtime-flash',block='1')
        self.run = dict(self.plan,run='case',ice='relay',relay='tcp',route_before='12',route_after='12',
                        route_ok='1',peer_stable='1',freeze_ms='350',status='ok')
        self.first = dict(run='case',window=1,route_id=3,nack_requests=3,nack_coalesced=1,
                          history_misses=1,sent_frames=55,tcp_sliced_frames=0,video_lost=2,freeze_ms=190)
        self.next = dict(self.first,window=2,tcp_sliced_frames=14,nack_requests=7,
                         audio_lost=1,freeze_ms=350)

    def check(self, *windows):
        return fb.examine(self.plan, self.run, windows)

    def test_distinct_observation_periods(self):
        r = self.check(self.first,self.next)
        self.assertEqual((r['initial_nack_requests'],r['subsequent_nack_requests']),(3,7))
        self.assertEqual(r['first_window_tcp_sliced_frames'],2)
        self.assertEqual(r['first_window_video_lost'],1)
        self.assertEqual(r['initial_freeze_ms']+r['subsequent_freeze_ms'],540)
        self.assertEqual(r['run_freeze_ms'],350)
        self.assertIsNone(r['first_window_audio_lost'])
        self.assertNotIn('case',str(r))

    def test_missing_differs_from_zero(self):
        self.run.update(route_ok='0',peer_stable='0',freeze_ms='',status='late')
        r = self.check(dict(self.first,audio_lost=0))
        self.assertEqual(r['first_window_audio_lost'],0)
        self.assertEqual(r['first_window_tcp_sliced_frames'],0)
        self.assertIsNone(r['initial_video_bytes'])
        self.assertIsNone(r['run_freeze_ms'])
        self.assertEqual((r['passed'],r['route_verified']),(0,0))
        self.assertIsNone(self.check(self.first,dict(self.first,window=2))['subsequent_audio_lost'])

    def test_mismatched_paths_or_windows(self):
        for change in [dict(window=1),dict(window=3),dict(route_id=2),dict(run='other')]:
            with self.assertRaises(ValueError):
                self.check(self.first,dict(self.next,**change))
        with self.assertRaises(ValueError):
            self.check()
        for key in ('slot','model','route_before','relay','route_after','peer_stable'):
            with self.subTest(key=key),self.assertRaises(ValueError):
                fb.examine(self.plan,{**self.run,key:'bad'},[self.first])

    def test_impossible_counters(self):
        for change in [dict(tcp_sliced_frames=1),dict(nack_coalesced=3),dict(history_misses=-1),
                       dict(video_lost=True),dict(nack_requests=3.5),dict(initial_video_bytes=-1)]:
            with self.assertRaises(ValueError):
                self.check(dict(self.first,**change))
        with self.assertRaises(ValueError):
            self.check(self.first,dict(self.next,tcp_sliced_frames=75))

    def test_udp_cannot_have_tcp_pacing(self):
        self.plan.update(mode='relay')
        self.run.update(mode='relay',relay='udp')
        with self.assertRaises(ValueError):
            self.check(dict(self.first,route_id=2),dict(self.next,route_id=2))
        r = self.check(dict(self.first,route_id=2,audio_lost=0),dict(self.next,route_id=2,tcp_sliced_frames=0))
        self.assertEqual(r['first_window_audio_lost'],2)


if __name__ == '__main__':
    unittest.main()
