import unittest
from rtc_start_quality import audit, startup


def windows(*rates):
    return [dict(run='r', window=i, window_ms=1000, video_kbps=value, framesReceived=48,
                 framesDecoded=47, sent_frames=50, max_frame_bytes=22000+i,
                 audio_lost=0, video_lost=1, audio_buffer_ms=100+i)
            for i,value in enumerate(rates, 1)]


class StartQuality(unittest.TestCase):
    def test_weighted_boundaries_and_partial_counts(self):
        sample = windows(900,900,900,1600)
        sample[1].pop('audio_lost')
        row = startup(sample)
        self.assertEqual((row['low'],row['mean_kbps'],row['initial_peak_bytes']),(1,1075,22001))
        self.assertEqual((row['sent'],row['received'],row['decoded']),(200,192,188))
        self.assertEqual((row['audio_lost_windows'],row['video_lost'],row['audio_lost']),(3,4,0))
        self.assertIsNone(row['freeze_ms'])
        self.assertEqual(row['audio_buffer_ms'],104)
        sample[-1]['window_ms'] = 1800
        self.assertEqual(startup(sample)['low'], 0)
        self.assertEqual(startup(windows(900,900,900,1700))['low'], 0)
        self.assertEqual(startup(windows(300,400,1100,1100))['low'], 0)

    def test_missing_does_not_move_observation_period(self):
        rows = windows(400,450,510,380,250)
        self.assertIsNone(startup(rows[1:])['low'])
        self.assertIsNone(startup(rows[:3])['low'])
        for field, value in [('video_kbps',None),('sent_frames',False),('max_frame_bytes',0),
                             ('window_ms',499),('framesReceived',float('nan')),('framesDecoded',-1)]:
            with self.subTest(field=field):
                self.assertIsNone(startup([{**rows[0],field:value}]+rows[1:])['low'])

    def test_all_attempts_and_unmatched_media(self):
        runs = [dict(run='r', slot='a', build='b', mode='ordinary', config='a',
                     block='z1', status='review')]
        rows = windows(500,500,600,400)
        self.assertIsNone(audit(runs,[])[0]['low'])
        self.assertEqual(audit(runs,rows)[0]['low'],1)
        with self.assertRaises(ValueError):
            audit(runs*2, rows)
        with self.assertRaises(ValueError):
            audit(runs, rows*2)
        with self.assertRaises(ValueError):
            audit(runs,[dict(run='unexpected')])
