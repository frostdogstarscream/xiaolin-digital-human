import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rtc_gap_history import decisions,route,verify,verify_js,analyze,FIELDS,totals


def row(i,signal=False,**kwargs):
    stats=dict(window=i,time_ms=i*1000,route_id=1,window_ms=1000,framesDecoded=49,
               freezeCount=0,freeze_ms=0,rtt_ms=24,audio_lost=0,video_lost=0,playout_target_ms=60,
               receive_gap_ms=220 if signal else 50,present_gap_ms=120 if signal else 47,
               audio_buffer_ms=120,video_buffer_ms=60)
    stats.update(kwargs)
    return stats


class Timing(unittest.TestCase):
    def test_prior_hints_not_counted_retroactively_and_recover(self):
        frames=[row(1,True,freezeCount=3,freeze_ms=610)]+[row(i)for i in range(2,9)]
        unchanged=copy.deepcopy(frames)
        steps=list(decisions(frames))
        self.assertEqual(frames,unchanged)
        self.assertEqual(steps[0]['expected'],[90,120,60,60])
        self.assertFalse(steps[0]['prior_diff'])
        self.assertEqual([s['timing']for s in steps],['current']+['earlier']*6+['none'])
        self.assertEqual([s['lead']for s in steps],[None,1,2,3,4,5,6,None])
        self.assertEqual([s['prior_diff']for s in steps],[0]+[1]*6+[0])
        self.assertEqual(steps[-1]['expected'],[60,60,60,60])
        verify_js([[[w[k] for k in FIELDS]for w in frames]],[[s['expected']for s in steps]])

    def test_bad_windows_are_not_silent_and_break_links(self):
        for args in [dict(time_ms=2801),dict(time_ms=1499),dict(window_ms=499),dict(window_ms=1801),
                     dict(audio_lost=None),dict(framesDecoded=False),dict(rtt_ms=-1)]:
            states=list(decisions([row(1,True),row(2,**args),row(3,freezeCount=1)]))
            self.assertEqual(states[-1]['timing'],'unknown')
            self.assertIsNone(states[-1]['lead'])
            self.assertEqual(states[-1]['prior_diff'],0)
        self.assertEqual(list(decisions([row(1,True),row(2,time_ms=2800)]))[-1]['lead'],1)
        self.assertEqual(list(decisions([row(1,True),row(2,time_ms=1500)]))[-1]['lead'],1)

    def test_loss_and_no_decode_cannot_produce_an_early_signal(self):
        for args in [dict(audio_lost=1),dict(video_lost=1),dict(video_buffer_ms=90),
                     dict(audio_buffer_ms=119),dict(receive_gap_ms=219),dict(present_gap_ms=119),
                     dict(video_buffer_ms=61),dict(framesDecoded=0)]:
            self.assertFalse(next(decisions([row(1,True,**args)]))['signal'])
        chain=list(decisions([row(1,True),row(2,True),row(3,True)]))
        self.assertEqual([r['signal']for r in chain],[1,1,1])
        self.assertEqual([r['applied']for r in chain],[1,0,0])
        self.assertEqual([r['prior_diff']for r in chain],[0,1,0])

    def test_gate_and_protocol(self):
        source=dict(protocol='udp',ice='prflx',relay='')
        checked=dict(status='ok',reason='',route_ok=1,model_seen=True)
        self.assertEqual(route(source,checked,[row(1)]),'direct')
        self.assertEqual(route(source,checked,[row(1,route_id=None)]),'missing_route')
        self.assertEqual(route(source,checked,[row(1),row(2,route_id=3)]),'mixed')
        self.assertEqual(route(source,dict(checked,status='failed'),[row(1)]),'incomplete')
        self.assertEqual(route(source,dict(checked,route_ok=0),[row(1)]),'unchecked')
        relay=dict(source,ice='relay',relay='udp')
        self.assertEqual(route(relay,checked,[row(1,route_id=2)]),'relay_udp')
        self.assertEqual(route(dict(relay,relay='tcp'),checked,[row(1,route_id=3)]),'not_udp')

    def test_mismatched_totals_and_javascript_cannot_pass(self):
        summary=dict(windows=1,playout='60',freezes=1,freeze_ms=250,window_freeze_ms=250)
        good=row(1,freezeCount=1,freeze_ms=250)
        verify(summary,[good])
        for bad in [dict(window=2),dict(window=1.0),dict(freezeCount=0),
                    dict(freeze_ms=251),dict(route_id=3),dict(playout_target_ms=30)]:
            with self.assertRaises(ValueError):
                verify(summary,[dict(good,**bad)])
        with self.assertRaises(ValueError):
            verify_js([[[good[k]for k in FIELDS]]],[[[90,120,60,60]]])

    def test_four_freezes_in_two_windows_do_not_become_four_previous_signals(self):
        rows=[row(1,True,freezeCount=3,freeze_ms=665),row(2,True,freezeCount=1,freeze_ms=220)]
        result=totals([dict(r,batch='x',slot='y',seen=3)for r in decisions(rows)])
        self.assertEqual((result['freezes'],result['signals'],result['current'],result['earlier']),(4,2,3,1))
        self.assertEqual((result['prior_diff'],result['prior_diff_ms']),(1,220))

    def test_runs_have_separate_state_and_output_is_exclusive(self):
        def session(name,signal):
            return (dict(batch='49',scope='design',slot=name,classification='direct'),
                    dict(windows=1,playout='60',freezes=0,freeze_ms=0,window_freeze_ms=0),[row(1,signal)])
        records=[session('x',True),session('y',False)]
        with tempfile.TemporaryDirectory()as base,patch('rtc_gap_history.source',return_value=records):
            target=Path(base)/'results'
            audit,summary,detail,_=analyze(Path(base),target,('49',))
            self.assertEqual(audit[0]['direct'],2)
            self.assertEqual(summary[0]['segments'],2)
            self.assertEqual(detail[1]['diff_windows'],0)
            before=(target/'statistics.csv').read_bytes()
            with self.assertRaises(FileExistsError):
                analyze(Path(base),target,('49',))
            self.assertEqual(before,(target/'statistics.csv').read_bytes())
