import unittest

import rtc_lab_series as series
from rtc_settle_audit import aggregate,recovery,start_window


def profile(mode='clean'):
    sample=dict(slot='N01',mode=mode,arm='A',group='1')
    hints=[dict(slot='N01',second=i,ms=i*1000,before=60,after=60,
                audio_mean=55.0,video_mean=44.0,framesDecoded=50,freezeCount=0,freeze_ms=0,
                audio_lost=0,video_lost=0)for i in range(1,49)]
    audio=[dict(slot='N01',second=i,elapsed_ms=i*1000,concealed=0)for i in range(49)]
    return sample,hints,audio


class Settling(unittest.TestCase):
    def test_explicit_and_isolated_registration(self):
        locked=series.orders('N')
        self.assertEqual(len(locked),32)
        self.assertEqual([p['mode']for p in locked[::4]],['clean','once','cluster','spaced']+
                         ['spaced','cluster','once','clean'])
        self.assertEqual(''.join(p['arm']for p in locked),'ABBA'*8)
        self.assertEqual(len(series.names('N')),31)
        for item in locked:
            self.assertEqual(item['offset_ms'],'0')
            self.assertEqual(item['seconds'],'48')
            cmd=series.command('N',item)
            self.assertIn('direct',cmd)
            self.assertEqual(cmd[-3:],['--offset','0','--settle'])
        for key in 'UHQV':
            self.assertNotIn('--settle',series.command(key,series.orders(key)[0]))

    def test_first_complete_nominal_window(self):
        for mode,n in [('clean',1),('once',5),('cluster',10),('spaced',11)]:
            self.assertEqual(start_window(mode),n)
            r,series_=recovery(*profile(mode))
            self.assertEqual(r['verified_ms'],(n+2)*1000)
            self.assertEqual(r['end_ok'],1)
            self.assertEqual(r['returned_ms'],0)
            self.assertEqual(sum(t['eligible']for t in series_),49-n)

    def test_hint_return_does_not_equal_recovery(self):
        sample,hints,audio=profile('once')
        hints[3]['after']=90
        for i in range(4,9):
            hints[i].update(before=90,after=90)
        hints[9]['before']=90
        for i in range(10,20):
            hints[i]['video_mean']=178
        r,states=recovery(sample,hints,audio)
        self.assertEqual((r['returned_ms'],r['verified_ms']),(10000,23000))
        self.assertEqual(r['video_over150_after_return'],10)
        self.assertFalse(states[9]['hinted'])

    def test_three_complete_stable_windows_and_relapse(self):
        for field,value in [('audio_mean',100.001),('video_mean',101),('audio_mean',None),
                         ('video_mean',''),('audio_lost',1),('video_lost',1),('framesDecoded',0),
                         ('freezeCount',1),('concealed',1)]:
            sample,hints,audio=profile()
            for n in (3,46):
                (audio[n] if field=='concealed' else hints[n-1])[field]=value
            r,_=recovery(sample,hints,audio)
            self.assertEqual((r['verified_ms'],r['relapsed'],r['end_ok']),(6000,1,0))
        sample,hints,audio=profile()
        hints[2]['audio_mean']=100
        self.assertEqual(recovery(sample,hints,audio)[0]['verified_ms'],3000)

    def test_no_estimation_when_horizon_is_too_short(self):
        a,h,u=profile()
        b=recovery(a,h,u)[0]
        for t in h[:-2]:
            t['video_mean']=190
        c=recovery(a,h,u)[0]
        self.assertEqual((c['verified_ms'],c['right_censored'],c['end_ok']),(None,1,0))
        result=aggregate([dict(a,**b),dict(a,**c)])
        self.assertIsNone(result[0]['verified_ms'])
        self.assertEqual(result[0]['right_censored'],1)

    def test_no_borrowing_from_neighbors(self):
        for args in [dict(ms=2010),dict(slot='N02'),dict(second=3),dict(before=90),
                     dict(video_mean='nan'),dict(audio_lost=-1),dict(framesDecoded=True)]:
            a,h,u=profile()
            h[1].update(args)
            with self.assertRaises(ValueError):
                recovery(a,h,u)
        a,h,u=profile()
        with self.assertRaises(ValueError):
            recovery(a,h,u[:-1])
        u[1]['elapsed_ms']=2801
        h[0]['ms']=2801
        with self.assertRaises(ValueError):
            recovery(a,h,u)
