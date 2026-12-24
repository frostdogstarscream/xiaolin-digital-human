import unittest
from compare_render_trials import compare, compare_motion, phase


class ComparisonTests(unittest.TestCase):
    def test_same_motion_and_delayed_lips(self):
        series=[0,1,4,1,2,5,7,4,2,4,2,4,7,2,0]
        self.assertEqual(phase(series,series),dict(offset=0,mae=0))
        self.assertEqual(phase(series,[0]+series[:-1])['offset'],1)
        with self.assertRaises(ValueError):
            phase([0]*15,series)

    def test_reject_missing_or_duplicate_motion_frames(self):
        data=[dict(build=arm,frame=i+2,delta=i%7) for arm in 'AB' for i in range(155)]
        self.assertEqual(compare_motion(data,'A','B')['offset'],0)
        for corrupted in (data[:-1],data[1:],data+[data[-1]]):
            with self.assertRaises(ValueError):
                compare_motion(corrupted,'A','B')

    def test_refuse_mismatched_measurements(self):
        windows=[dict(run=str(n),build=arm,mode='ordinary',status='ok',route_ok='1',
                      size='1080x1920',stable='1',speech='100',aligned='100',errors='0',gaps='0',
                      model='plus',material='D',lip='v5',precision='half',codec='H264',browser='Edge',
                      test='same',entry='6445',port='10347',block='1',decode_fps='50',display_fps='48',
                      infer_ms='37',compose_ms='1.3',detail='172',av_abs_ms=30,av_p95_ms=65,
                      freezes=0,video_lost=0,audio_lost=0,parallel=0)
                 for n,arm in enumerate('ABBA')]
        turns=[dict(run=w['run'],turn=i+1,firstMs=2200,asrMs=700,modelMs=920,renderMs=310,browserMs=270)
               for w in windows for i in range(6)]
        self.assertFalse(compare(windows,turns,'A','B')['review_latency'])
        for key,value in [('aligned','99'),('errors',1),('route_ok','0'),('block','2'),
                          ('codec','VP8'),('model','flash'),('stable','0'),('size','720x1280')]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                compare([dict(windows[0],**{key:value}),*windows[1:]],turns,'A','B')
        with self.assertRaises(ValueError):
            compare(windows,turns[1:],'A','B')
        turns[8]['firstMs']=2500
        self.assertTrue(compare(windows,turns,'A','B')['review_latency'])
