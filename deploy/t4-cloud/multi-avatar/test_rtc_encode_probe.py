import unittest

from rtc_encode_probe import compare, region, source, PairedEncode


class PairedQuality(unittest.TestCase):
    def test_regions_are_clipped_and_never_empty(self):
        self.assertEqual(region((0,0,256,256),True),(slice(138,227),slice(57,199)))
        self.assertEqual(region((-7,-6,1120,2100),False),(slice(0,1920),slice(0,1080)))
        with self.assertRaises(ValueError):
            region((1200,20,1300,200),False)

    def test_source_can_be_piped_without_access_to_working_copy(self):
        ns={'__name__':'isolated_test'}
        exec(source(),ns)
        self.assertTrue(callable(ns['pose_run']))
        self.assertTrue(callable(ns['run_pair']))
        with self.assertRaises(ValueError):
            ns['pose_run'](b'wrong input')

    def test_exact_and_distorted_numeric_planes(self):
        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest("Only run image math where the probe libraries are installed")
        a=np.arange(16*16,dtype=np.uint8).reshape(16,16)
        self.assertEqual(compare(a,a),dict(psnr=None,equal=1,ssim8=1.0))
        self.assertAlmostEqual(compare(a,255-a)['psnr'],4.737,delta=.005)
        self.assertLess(compare(a,255-a)['ssim8'],0)
        for v in (a[:3],a[:,:15],a.astype(float)):
            with self.assertRaises(ValueError):
                compare(a,v)

    def test_missing_or_delayed_frames_cannot_be_accepted(self):
        pair=PairedEncode()
        with self.assertRaises(RuntimeError):
            pair.finish(156)
        pair.rows=[{}]*312
        class Decoder:
            def decode(self,p):
                return [object()]
        pair.codecs=[('A',None,None,Decoder())]
        with self.assertRaises(RuntimeError):
            pair.finish(156)
