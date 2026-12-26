from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import rtc_pressure_split as pressure


class PressureSplit(unittest.TestCase):
    def test_no_substitution_of_pilots_or_mixed_interventions(self):
        row = dict(state='measured',group='1',mode='rate_only',fault='clean')
        self.assertEqual(pressure.selection(row),'included')
        for key,value,why in [('state','invalid','invalid'),('group','0','pilot'),
                              ('mode','udp','other_route'),('fault','both','additional_faults')]:
            self.assertEqual(pressure.selection(dict(row,**{key:value})),why)

    def test_sheet_mismatch_aborts_before_opening_receipts(self):
        with TemporaryDirectory() as directory:
            f = Path(directory)/'rtc-b433-loopback'/'runs.csv'
            f.parent.mkdir()
            f.write_text('slot,mode\nL01,tcp\n',encoding='utf8')
            with self.assertRaisesRegex(ValueError,'Unrecognized'):
                pressure.load(Path(directory),'433')

    def test_group_counts_checks_and_freezes_separately(self):
        base = dict(study='433',mode='tcp',arm='A',early_audio_ms=40,later_audio_ms=5,
                    early_checks=0,all_checks=0,terminal_check=0,all_freezes=0,first_stop_ms=None)
        rows = [dict(base,slot='L'+str(i),group=str(i//2)) for i in range(4)]
        rows[0].update(all_checks=2,early_checks=1)
        rows[2].update(all_freezes=3)
        summary = next(pressure.aggregate(rows))
        self.assertEqual(summary['observed_stops'],0)
        self.assertIsNone(summary['first_stop_min_ms'])
        self.assertEqual(summary['checking_runs'],1)
        self.assertEqual(summary['checking_samples'],2)
        self.assertEqual(summary['frozen_runs'],1)
        self.assertEqual(summary['freezes'],3)
        for changed in [rows[:3],rows[:3]+rows[:1],rows[:3]+[dict(rows[-1],group='0')]]:
            with self.assertRaisesRegex(ValueError,'Incomplete'):
                next(pressure.aggregate(changed))

    def test_reader_samples_must_prove_the_watermark(self):
        point = [620,140000,4000,136000,1,1,0,0,0]
        trial = dict(points=[point],limit=65536,stops=1)
        self.assertEqual(pressure.reader_stop(trial)['first_stop_ms'],620)
        point[1],point[3] = 132000,128000
        with self.assertRaisesRegex(ValueError,'pause'):
            pressure.reader_stop(trial)
