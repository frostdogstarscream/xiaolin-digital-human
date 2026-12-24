from types import SimpleNamespace
import unittest
from unittest.mock import patch
from rtc_nic_probe import (NicObserver, COUNTERS, deltas, offset_bounds, clock_interval)
from rtc_nic_summary import summarize,join


def counters(t,n):
    return [t,t+2]+[n]*4+[0]*4


def clock():
    return {k:dict(server=[[100,111,102],[200,210,202]],
                   receiver=[[100,103,102],[200,203,202]])
            for k in ('before','after')}


class ReceiverCounters(unittest.TestCase):
    def test_numeric_only(self):
        data=SimpleNamespace(**dict.fromkeys(COUNTERS,1000),secret='not exported')
        with patch('rtc_nic_probe.wall_ms',side_effect=[1,2,3,4,5,6]):
            observer=NicObserver(lambda:data)
            observer.sample()
            data.errin=False
            observer.sample()
            observer.read=lambda:{}['missing']
            observer.sample()
        self.assertEqual(observer.rows,[[1,2]+[1000]*8,[3,4],[5,6]])

    def test_resets_and_missing_not_bridged(self):
        rows=[counters(1000,0),counters(2000,40),[3000,3001],
              counters(4000,400),counters(5000,100),counters(6000,120),counters(10000,140)]
        diff=deltas(rows)
        self.assertEqual([r['bytes_recv']for r in diff],[40,20])
        with self.assertRaises(ValueError):
            deltas(rows+[[20000,20001,'redacted']])
        with self.assertRaises(ValueError):
            deltas(rows+[[9000,9001]])

    def test_clock_shift_and_skew(self):
        self.assertEqual(offset_bounds([[1,8,3],[4,10,4]]),(5,7))
        with self.assertRaises(ValueError):
            offset_bounds([[10,10,10],[100,120,100]])
        self.assertEqual(clock_interval(clock())['offset_ms'],8)
        self.assertEqual(join([],[],dict(uncertainty_ms=201)),[])

    def test_pair_with_gap(self):
        data=dict(clock=clock(),samples=[counters(1000,0),counters(2000,10000),
                 counters(3000,20100),[4000,4000],counters(5000,30400)])
        media=[dict(window=i,time_ms=1000*i+9,window_ms=1000,video_lost=100 if i==2 else 0)
               for i in range(2,6)]
        s,_,pairs=summarize(data,media)
        self.assertEqual(s['paired_windows'],2)
        self.assertEqual(s['burst'],dict(n=1,rx_kbps=80,tx_kbps=80))
        self.assertEqual(s['other']['rx_kbps'],80.8)
        self.assertEqual(pairs[0]['sample_error_ms'],0)
        self.assertEqual(s['errin'],0)
