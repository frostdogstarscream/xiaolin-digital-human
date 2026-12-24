import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from compare_rtc_trials import verify_switch

from rtc_fast_nic import DeviceSampler
from rtc_receiver_join import browser,export,increments,inspect_gaps


def clock():
    return dict(begin=[2004,2005],end=[7996,7996],origin=2000,overflow=0,
                delays=[[2903,3070]],background=False,decoder='unknown',efficient=None)


def device(interval=50,during=0):
    count=0
    rows=[]
    for t in range(0,6000,interval):
        count+=during if 3000<t<=3300 else 30
        rows.append([2000+t,2001+t,1000*count,0,count,0,0,0,0,0])
    return dict(samples=rows,stopped=True,full=False,interval_ms=interval)


def frames():
    return [dict(frame=14,presentation_ms=3050,received_ms=3000),
            dict(frame=15,presentation_ms=3350,received_ms=3300)]


class ReceiverTest(unittest.TestCase):
    def test_period_requires_measurement(self):
        for enabled,period in [(False,1000),(True,50)]:
            n=30000//period
            r=dict(run='example',mode='ordinary',config='b4slice',slice_enabled='True',small_enabled='False',
                   pause_enabled='False',pause_vad='600',pause_barge='False',pause_kiosk='True',
                   margin_enabled='False',early_enabled='False',nic_period=str(period),nic_verdict='measured',
                   nic_median=str(period),nic_intervals=str(n),nic_valid=str(n),nic_page_ms='30010',nic_run_ms='30000')
            verify_switch(r,'receiver',enabled)
            for fault in (dict(nic_period='200'),dict(nic_verdict='missing'),dict(nic_valid='0'),
                          dict(nic_median='90'),dict(nic_page_ms='40000'),dict(nic_median='nan')):
                with self.assertRaises(ValueError):
                    verify_switch({**r,**fault},'receiver',enabled)

    def test_whole_samples(self):
        for n,meaning in ((0,'no_arrivals'),(1,'low_arrivals'),(30,'traffic_observed')):
            summary,rows,spans=inspect_gaps(frames(),device(during=n),clock(),50)
            self.assertEqual(summary['valid'],119)
            self.assertEqual(summary['drift_ms'],-1)
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]['samples'],4)
            self.assertEqual(rows[0]['coverage_ms'],200)
            self.assertEqual(rows[0]['scheduler_overlap_ms'],20)
            self.assertEqual(rows[0]['evidence'],meaning)
            self.assertEqual(rows[0]['rx_packets'],n*4)
            self.assertEqual(len(spans),119)

    def test_unassignable(self):
        for miss in (None,3010,2860):
            rows=frames()
            rows[1]['received_ms']=miss
            _,gaps,_=inspect_gaps(rows,device(),clock(),50)
            self.assertEqual(gaps[0]['evidence'],'no_long_receive_interval')
        _,gaps,_=inspect_gaps(frames(),device(1000),clock(),1000)
        self.assertEqual(gaps[0]['evidence'],'coarse')
        short=frames()
        short[1].update(received_ms=3139,presentation_ms=3170)
        self.assertFalse(inspect_gaps(short,device(),clock(),50)[1])

    def test_sparse_and_counter_reset(self):
        obs=device()
        obs['samples'][62][2]=0
        self.assertEqual(len(increments(obs,50)),118)
        del obs['samples'][60:64]
        self.assertEqual(inspect_gaps(frames(),obs,clock(),50)[1][0]['evidence'],'insufficient')
        obs=device()
        obs['samples'][90]=obs['samples'][90][:2]
        obs['samples'][30][1]+=30
        self.assertEqual(len(increments(obs,50)),115)
        obs=device()
        for r in obs['samples']:
            r[2]=r[4]=0
        self.assertEqual(inspect_gaps(frames(),obs,clock(),50)[1][0]['evidence'],'unstable_reference')

    def test_inconsistent_clock_or_shape(self):
        for changes in (dict(background=True),dict(overflow=1),dict(delays=[[100,199],[150,260]]),
                        dict(end=[7996,8017]),dict(decoder='arbitrary'),dict(efficient='1')):
            with self.assertRaises(ValueError):
                browser({**clock(),**changes})
        for changes in (dict(interval_ms=1000),dict(stopped=False),dict(full=True),dict(samples=[[0,0],[0,1]])):
            with self.assertRaises(ValueError):
                increments({**device(),**changes},50)
        with self.assertRaises(ValueError):
            inspect_gaps([dict(frame=6,presentation_ms=9999)],device(),clock(),50)

    def test_observer_is_bounded(self):
        for rate in (-1,0,50.0,100):
            with self.assertRaises(ValueError):
                DeviceSampler(lambda:None,rate)
        observer=DeviceSampler(lambda:None,50)
        observer.limit=1
        with patch('rtc_fast_nic.time.monotonic',side_effect=[2,2.051,2.061]), \
                patch.object(observer.stop,'wait',return_value=False) as wait:
            observer._collect()
        self.assertAlmostEqual(wait.call_args[0][0],.039)
        self.assertEqual(len(observer.rows),1)

    def test_export_requires_matching_slot_and_interval(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)
            (p/'avatar-engine-rtc-runs.csv').write_text('slot,run,frames\nZ01,foo,2\n')
            (p/'sampler.csv').write_text('slot,period_ms\nZ01,50\n')
            with gzip.open(p/'frames.jsonl.gz','wt') as f:
                for row in frames():
                    f.write(json.dumps(dict(run='foo',**row))+'\n')
            path=p/'trial.json'
            path.write_text(json.dumps(dict(run='foo',device=device(),browser=clock())))
            export(path,p,'Z01',p/'out')
            self.assertIn('no_arrivals',(p/'out/gaps.csv').read_text())
            self.assertIn('\n0,51,50,',(p/'out/net.csv').read_text())
            with self.assertRaises(FileExistsError):
                export(path,p,'Z01',p/'out')
            with self.assertRaises(ValueError):
                export(path,p,'Z02',p/'missing')
            (p/'sampler.csv').write_text('slot,period_ms\nZ01,1000\n')
            with self.assertRaises(ValueError):
                export(path,p,'Z01',p/'bad')
