import unittest
from rtc_voice_cohorts import describe, summarize


class VoiceCohorts(unittest.TestCase):
    def setUp(self):
        self.plans=[dict(slot='M'+str(i),block='M2',mode='gap1200',config='a',
                         arm='A',phase='locked',questions='1') for i in range(2)]
        a,b=[dict(p,run=p['slot']+'-attempt',questions=1,status='ok') for p in self.plans]
        b.update(status='review',questions=None)
        self.t=dict(runs=[a,b],checks=[
            dict(run=a['run'],slot=a['slot'],complete_summary=1,exit_code=0),
            dict(run=b['run'],slot=b['slot'],complete_summary=0,exit_code=1,reason='split_input')],
            turns=[dict(run=a['run'],firstMs=1900),dict(run=b['run'],firstMs=200)],
            voice=[dict(run=b['run'],endpoint_holds=1)],
            media=[dict(run=b['run'],video_lost=22,audio_lost=0)])

    def test_retain_partial_without_imputing_answers(self):
        row,=summarize(self.t,self.plans)
        self.assertEqual(row['attempted'],2)
        self.assertEqual(row['passed'],1)
        self.assertEqual(row['firstMs_median'],1900)
        self.assertEqual(row['recorded_turns'],1)
        self.assertEqual(row['reasons'],'split_input=1')
        self.assertEqual(row['video_lost'],22)
        self.assertEqual(row['audio_lost'],0)
        self.assertIsNone(row['freezeCount'])
        self.assertEqual(row['missing_media_runs'],1)
        self.assertEqual(row['endpoint_holds'],1)

    def test_reject_omitted_failure_and_reordering(self):
        with self.assertRaises(ValueError):
            summarize(self.t,self.plans[::-1])
        self.t['checks'][1]['reason']=None
        with self.assertRaises(ValueError):
            summarize(self.t,self.plans)

    def test_early_probe_is_a_separate_stratum(self):
        self.plans[1]['phase']='diagnostic'
        a,b=summarize(self.t,self.plans)
        self.assertEqual(a['attempted'],1)
        self.assertEqual(b['passed'],0)
        self.assertIsNone(b['firstMs_p95'])
        self.assertEqual(describe([None,*range(20)])['p95'],18)
        with self.assertRaises(ValueError):
            describe([float('inf')])
