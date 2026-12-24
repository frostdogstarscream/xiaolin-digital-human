import copy
import json
import unittest

from rtc_efficiency_probe import PROFILES, source
from rtc_efficiency_summary import summarize_profile
from test_rtc_encode_summary import fixture


def profile_data(name='p7weak'):
    data=fixture()
    data.update(profile=name,reverse=False)
    for r in data['pairs']:
        rate=8_000_000 if r['arm']=='A' else PROFILES[name][0]*1000
        r.update(encode_us=4200,filler=14,nals=2,uv_mae=.6,
                 target=rate,reported=rate,bytes=200 if r['arm']=='A' else 164)
        for area in ('image','face','mouth'):
            r[area+'_psnr']=42
            r[area+'_ssim8']=.97
    return data


class EfficiencyScreen(unittest.TestCase):
    def test_source_has_no_external_runner_dependency(self):
        for name in PROFILES:
            ns={'__name__':'probe'}
            exec(source(name,True),ns)
            self.assertEqual(ns['selected_case'],(name,True))
            self.assertTrue(callable(ns['pose_run']))
            with self.assertRaises(RuntimeError):
                ns['paired_efficiency'](b'',None,name,True)
        with self.assertRaises(ValueError):
            source('custom')

    def test_pairing_and_no_unsafe_fields(self):
        data=profile_data()
        clean,report=summarize_profile(data,'p7weak')
        self.assertTrue(report['eligible'])
        self.assertNotIn('redact',json.dumps([clean,report]))
        self.assertFalse(summarize_profile(profile_data('unchanged'),'unchanged')[1]['eligible'])
        with self.assertRaises(ValueError):
            summarize_profile(data,'p7weak',True)
        with self.assertRaises(ValueError):
            summarize_profile(data,'p7mid')
        for field,value in (('target',8_000_000),('nals',0),('encode_us',True),('filler',9999),
                            ('uv_mae',float('nan'))):
            broken=copy.deepcopy(data)
            broken['pairs'][1][field]=value
            with self.assertRaises(ValueError):
                summarize_profile(broken,'p7weak')

    def test_a_better_bitrate_does_not_outweigh_delayed_or_damaged_frames(self):
        for field,value,issue in (('encode_us',11_000,'timing_or_rate_B'),('bytes',201,'all_volume'),
                                  ('face_psnr',41,'all_face'),('mouth_ssim8',.96,'all_mouth'),
                                  ('uv_mae',.66,'all_chroma'),('reported',2,'timing_or_rate_B'),
                                  ('idr',1,'idr_sequence')):
            data=profile_data()
            for row in data['pairs'][1::2]:
                row[field]=value
            _,report=summarize_profile(data,'p7weak')
            self.assertIn(issue,report['issues'])
            self.assertFalse(report['eligible'])

    def test_tail_defect_and_peak_are_separate_from_median(self):
        data=profile_data()
        for r in data['pairs'][1:21:2]:
            r['mouth_psnr']=38
        data['pairs'][51]['bytes']=400
        _,report=summarize_profile(data,'p7weak')
        self.assertIn('all_mouth',report['issues'])
        self.assertIn('all_peak',report['issues'])
