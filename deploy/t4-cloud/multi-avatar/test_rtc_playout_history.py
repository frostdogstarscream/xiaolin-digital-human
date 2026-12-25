import csv
import tempfile
import unittest
from pathlib import Path

from rtc_playout_history import (balanced, checked, counters, export, group_stats,
                                  no_reported_loss, samples)


class History(unittest.TestCase):
    docs = Path(__file__).resolve().parents[3]/'docs'

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.path = self.base/'avatar-engine-rtc-jitter.csv'

    def test_counter(self):
        self.assertIsNone(samples(None))
        self.assertIsNone(samples(''))
        self.assertEqual(samples('0'),0)
        self.assertEqual(samples(4800),4800)
        for invalid in ['-1','12.5','5e2',True,0.5,-1,2**53,'0'*200,'+2',' ','NaN']:
            with self.assertRaises(ValueError):
                samples(invalid)

    def test_different_start_end(self):
        self.path.write_text('run,sample,concealed\nx,1,1680\nx,2,2640\n',encoding='utf8')
        r = counters(self.base,[dict(run='x',concealed='2640')])['x']
        self.assertEqual((r['concealed'],r['period_sum'],r['period_first'],r['period_later']),
                         (2640,4320,1680,2640))

    def test_no_false_zero(self):
        r = counters(self.base,[dict(run='x')])['x']
        self.assertIsNone(r['concealed'])
        self.assertIsNone(r['period_sum'])
        self.path.write_text('run,sample,concealed\nx,1,0\nx,2,\n',encoding='utf8')
        r = counters(self.base,[dict(run='x')])['x']
        self.assertEqual(r['period_first'],0)
        self.assertIsNone(r['period_sum'])
        self.assertIsNone(r['period_later'])

    def test_invalid_or_duplicate_record(self):
        for bad in ['y,1,1320','x,2,120','x,1,500\nx,1,560','x,1,1.1']:
            self.path.write_text('run,sample,concealed\n'+bad+'\n',encoding='utf8')
            with self.assertRaises(ValueError):
                counters(self.base,[dict(run='x')])

    def test_group_complete_only(self):
        items = [dict(arm='B',block='w',concealed=n) for n in ['480','960']]
        self.assertEqual(balanced(items,['w'],'B'),15)
        self.assertIsNone(balanced(items,['w'],'A'))
        items[-1]['concealed'] = ''
        self.assertIsNone(balanced(items,['w'],'B'))

    def test_absence_is_not_zero(self):
        row = dict(status='ok',reason='',route_ok=1,concealed=4800,video_lost=0,audio_lost=0,
                   window_vloss=0,window_aloss=0,freeze_ms=0,freezes=0,window_freeze_ms=None,seconds=15)
        self.assertTrue(no_reported_loss(row))
        self.assertFalse(no_reported_loss(dict(row,window_vloss=None)))
        self.assertFalse(no_reported_loss(dict(row,audio_lost=1)))
        self.assertFalse(checked(dict(row,reason='guard_stop')))
        self.assertFalse(checked(dict(row,route_ok=None)))
        out = group_stats('group',[row,dict(row,window_aloss=None),dict(row,status='failed')])
        self.assertEqual((out['attempts'],out['complete'],out['no_loss'],out['at_least_4800']),(3,2,1,1))
        self.assertEqual((out['no_freeze_main'],out['no_freeze_both']),(1,0))

    def test_frozen_history(self):
        from unittest.mock import patch
        from rtc_review import LABELS
        keys = ('41','42','43','43-special','44','44-pause','45','46','47','48','49','410','411','425')
        with patch('rtc_review.LABELS',{k:LABELS[k] for k in keys}):
            all_rows = export(self.docs,self.base/'export')[0]
        self.assertEqual((all_rows['attempts'],all_rows['complete'],all_rows['no_loss'],
                          all_rows['at_least_4800'],all_rows['no_freeze_main'],all_rows['no_freeze_both']),
                         (395,354,220,71,16,12))
        with (self.base/'export/samples.csv').open(encoding='utf8') as fp:
            rows = list(csv.DictReader(fp))
        wet = [s for s in rows if s['measured']=='1' and int(s['period_sum'] or 0)>int(s['concealed'])]
        self.assertEqual(len(wet),8)
