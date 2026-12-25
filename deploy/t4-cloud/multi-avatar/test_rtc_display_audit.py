import copy
import unittest
from unittest.mock import patch
import hashlib
import json
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory

from compare_rtc_trials import verify_switch
from rtc_display_audit import measure,audit_display,export_traces
from rtc_trial_report import attach_display


def fixture():
    refresh=[[i*10000]*2 for i in range(221) if not 71<=i<80]
    frames=[]
    rows=[]
    for i in range(111):
        if 36<=i<40:
            continue
        dt=i*20000
        step=dt-(rows[-1][1] if rows else 0)
        rows.append([i+1,dt,dt+5000,dt,dt+500,i+1,0,20,
                     step*90//1000 if i else None])
        frames.append(dict(frame=i+1,presentation_ms=i*20,run='abc-ordinary'))
    return dict(version=1,frames=rows,refresh=refresh,overflow=0,hidden=0,
                errors=0,attached=True),frames


class Display(unittest.TestCase):
    def test_quality_changes_and_callback_skips_are_separate(self):
        trace,frames=fixture()
        for n,r in enumerate(trace['frames']):
            r[6]=int(n>=3)+int(n>=36)+int(n>=44)+int(n>=47)+int(n>=50)
        trace['frames'][10][5]+=1
        trace['frames'][44][8]=None
        trace['frames'][47][8]=3600
        trace['frames'][50][8]=0
        stats,_=measure(trace,frames)
        self.assertEqual(stats['drops_single'],4)
        self.assertEqual(stats['drops_multi'],1)
        self.assertEqual(stats['drops_rtp_equal'],2)
        self.assertEqual(stats['drops_rtp_unknown'],1)
        self.assertEqual(stats['drops_rtp_excess'],1)
        self.assertEqual(stats['drops_rtp_short'],1)
        self.assertEqual(stats['multi_no_drops'],0)
        self.assertEqual((stats['quality_ahead'],stats['quality_behind']),(1,1))

    def test_long_empty_intervals_distinguish_single_and_multi_submission(self):
        trace,_=fixture()
        for n,r in enumerate(trace['frames']):
            r[1]+=121000*(int(n>=36)+int(n>=52))
        stats,_=measure(trace)
        self.assertEqual((stats['gap_single'],stats['gap_multi']),(1,1))
        self.assertEqual(stats['multi_no_drops'],1)

    def test_missing_callbacks_are_not_dropped_frames(self):
        t,frames=fixture()
        m,events=measure(t,frames)
        self.assertEqual((m['submitted_without_callback'],m['dropped_delta']),(4,0))
        self.assertEqual((m['rtp_valid'],m['rtp_excess'],m['submission_excess']),(106,0,0))
        self.assertEqual((m['raf_over50'],m['multi_with_refresh_gap']),(1,1))
        self.assertEqual(m['submit_hz'],50)
        self.assertLess(m['callback_hz'],49)
        self.assertEqual([e['rtp_steps'] for e in events if e['step']>1],[5])

    def test_missing_repeat_skipped_and_bad_clock_are_separate(self):
        t,f=fixture()
        for i,v in enumerate((0,5400,1799,910800,None),1):
            t['frames'][i][8]=v
        m,_=measure(t,f)
        self.assertEqual((m['rtp_unknown'],m['rtp_excess'],m['submission_excess']),(3,2,1))
        self.assertEqual(m['dropped_delta'],0)

    def test_reject_mixed_or_incomplete_evidence(self):
        t,f=fixture()
        for d in (dict(attached=False),dict(overflow=1),dict(errors=1),dict(hidden=1),
                  dict(refresh=t['refresh'][30:]),dict(refresh=t['refresh'][:20])):
            with self.assertRaises(ValueError):
                measure(dict(t,**d),f)
        for col,bad in ((0,1),(1,0),(6,999),(7,True),(8,2**32)):
            changed=copy.deepcopy(t)
            changed['frames'][2][col]=bad
            with self.assertRaises(ValueError):
                measure(changed,f)
        for broken in (f[10:],f+[f[1]],[dict(f[0],presentation_ms=1)]+f[1:]):
            with self.assertRaises(ValueError):
                measure(t,broken)

    def test_strict_switch(self):
        m,_=measure(*fixture())
        a=dict(run='test',config='b4slice',slice_enabled='True',small_enabled='False',
               pause_enabled='False',pause_kiosk='True',pause_vad='600',pause_barge='False',
               margin_enabled='False',frames='107',mode='ordinary',display_result='off')
        b=dict(a,display_result='measured',**{'display_'+k:str(v) for k,v in m.items()})
        verify_switch(a,'display',False)
        verify_switch(b,'display',True)
        for k,v in [('result','partial'),('matched','104'),('rtp_steps','105'),
                    ('rtp_unknown','1'),('submissions','105'),('dropped_delta','111')]:
            with self.assertRaises(ValueError):
                verify_switch(dict(b,**{'display_'+k:v}),'display',True)
        with self.assertRaises(ValueError):
            verify_switch(dict(b,display_result='off'),'display',False)

    @patch('rtc_voice_experiment.audit')
    def test_bind_trial_and_export_only_numeric_fields(self,base):
        t,f=fixture()
        base.return_value=dict(runs=[dict(run='abc-ordinary')],frames=f)
        with TemporaryDirectory() as name:
            root=Path(name)
            (root/'sealed').mkdir()
            hashes={}
            for k,filename in [('display_probe','sealed/rtc_display_probe.cjs'),
                               ('display_runner','port.cjs')]:
                raw=filename.encode()
                (root/filename).write_bytes(raw)
                hashes[k]=hashlib.sha256(raw).hexdigest()
            plan=dict(slot='N00',config='b4slice',mode='ordinary',arm='B',display='1',**hashes)
            path=root/'abc-display.json'
            path.write_text(json.dumps(dict(run='abc-ordinary',trace=t,unrelated='not exported')))
            receipt=dict(key='abc',display=True,display_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),**hashes)
            (root/'ab.jsonl').write_text(json.dumps(receipt))
            r=audit_display(root,[plan])
            self.assertEqual(r['runs'][0]['display_result'],'measured')
            export_traces(root,r,root)
            record=json.loads(gzip.decompress((root/'display.jsonl.gz').read_bytes()))
            self.assertEqual(set(record),{'run','frames','refresh'})
            data={'abc-ordinary':dict(row=r['runs'][0],
                     frames=[[z['frame'],z['presentation_ms']] for z in f])}
            attach_display(data,root/'display.jsonl.gz')
            self.assertEqual(data['abc-ordinary']['display'][41][:2],[5,5])
            data['abc-ordinary']['row']=dict(r['runs'][0],display_submissions=50)
            with self.assertRaises(ValueError):
                attach_display(data,root/'display.jsonl.gz')
            with self.assertRaises(ValueError):
                audit_display(root,[dict(plan,display_probe='wrong')])
            path.write_text('{}')
            with self.assertRaises(ValueError):
                audit_display(root,[plan])
