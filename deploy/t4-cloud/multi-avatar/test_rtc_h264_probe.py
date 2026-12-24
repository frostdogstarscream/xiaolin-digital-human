import unittest

from rtc_h264_probe import CASES,check_sets,source
from rtc_h264_summary import accepts,summarize_profile
from test_rtc_efficiency import profile_data


def capabilities(code='64001f'):
    row=dict(profile=code,asymmetry=True)
    return dict(browser='1.2.3.4',mode=1,capable=[row],offered=[row])


class CaseTest(unittest.TestCase):
    def test_probe_works_only_in_isolated_renderer(self):
        for key in CASES:
            ns={'__name__':'probe'}
            exec(source(key,True),ns)
            self.assertEqual(ns['selected_case'],(key,True))
            self.assertTrue(callable(ns['pose_run']))
            with self.assertRaises(RuntimeError):
                ns['paired_profile'](b'',None,key,True)
        with self.assertRaises(ValueError):
            source('custom')

    def test_must_appear_in_receiver_and_offer(self):
        self.assertTrue(accepts(capabilities(),'High'))
        self.assertTrue(accepts(capabilities('4d001f'),'Main'))
        self.assertFalse(accepts(capabilities(),'Main'))
        for change in [dict(browser='foo'),dict(mode=0),dict(offered=[]),dict(capable=None),
                       dict(offered=capabilities('64002a')['offered']),
                       dict(capable=[dict(profile='64001f',asymmetry='1')])]:
            self.assertFalse(accepts({**capabilities(),**change},'High'))

    def test_sequence_indicators(self):
        self.assertEqual(check_sets([bytes([7,77,0,42]),bytes([9])],'Main'),1)
        self.assertEqual(check_sets([bytes([0x67,66,224,42])],'Baseline'),1)
        for seq in [[7,66,0,42],[7,100,0,31],[7]]:
            with self.assertRaises(RuntimeError):
                check_sets([bytes(seq)],'High')

    def test_matching_labels_do_not_substitute_for_sequence_observations(self):
        data=profile_data('p7mid')
        data['profile']='p7high68'
        for row in data['pairs']:
            row.update(profile_idc=66 if row['arm']=='A' else 100,sequence_headers=int(row['i']==0),level_idc=42)
        _,report=summarize_profile(data,'p7high68',False,capabilities())
        self.assertTrue(report['eligible'])
        with self.assertRaises(ValueError):
            summarize_profile(data,'p7high68',False,capabilities('4d001f'))
        for key,value in [('profile_idc',77),('level_idc',31),('sequence_headers',0)]:
            original=data['pairs'][1][key]
            data['pairs'][1][key]=value
            with self.assertRaises(ValueError):
                summarize_profile(data,'p7high68',False,capabilities())
            data['pairs'][1][key]=original
