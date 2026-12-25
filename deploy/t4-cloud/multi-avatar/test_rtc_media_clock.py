import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from compare_rtc_trials import verify_switch
from rtc_media_clock import MASK, audit_clocks, join, metrics, origins


class MediaClock(unittest.TestCase):
    def setUp(self):
        self.meta=dict(clock_bound=1,clock_faults=0,clock_audio_phase=MASK-50,clock_video_phase=MASK,
                       clock_audio_units=120,clock_video_units=120)
        self.audio=[[((MASK-50)+i*960)&MASK,50+i*20,52+i*20,i%2] for i in range(120)]
        self.video=[[i+1,70+i*20,80+i*20,(MASK+1800*i)&MASK,72+i*20] for i in range(115)]
        self.clock=dict(audio=self.audio,video=self.video,missing=0,overflow=0,errors=0,changed=0,invalid=0)
        self.frames=[dict(frame=n,presentation_ms=p,display_ms=t) for n,p,t,_,_ in self.video]

    def measure(self):
        rows=join(self.clock,[self.meta],self.frames)
        return metrics(rows,len(self.frames))

    def test_relative_clock_wrap_both_ways(self):
        self.assertEqual(self.measure()['clock_signed_ms'],30)
        self.assertEqual(self.measure()['clock_voiced'],58)
        for a in self.audio:
            a[1]+=80
            a[2]+=80
        m=self.measure()
        self.assertEqual((m['clock_no_bracket'],m['clock_signed_ms'],m['clock_joined']),(3,-50,112))
        self.assertEqual(m['clock_abs_p95_ms'],50)
        self.assertEqual(m['clock_result'],'observed')

    def test_do_not_bridge_stalls_or_wrong_frames(self):
        del self.audio[11:25]
        self.video[30][-1]=None
        self.clock['missing']=1
        self.frames[31]['display_ms']+=3
        self.frames[32]['presentation_ms']+=1
        self.video[33][-1]-=150
        rows=join(self.clock,[self.meta],self.frames)
        self.assertEqual(rows[10]['reason'],'wide_bracket')
        self.assertIsNone(rows[10]['clock_difference_ms'])
        self.assertEqual([x['reason'] for x in rows[30:34]],
                         ['no_video_source','unmatched','unmatched','uncertain_display'])
        self.assertEqual(metrics(rows,len(self.frames))['clock_result'],'sparse')

    def test_changing_or_missing_encoder_phase(self):
        no_phase={k:v for k,v in self.meta.items() if not k.endswith('_phase')}
        self.assertEqual(origins([self.meta,no_phase]),dict(audio=MASK-50,video=MASK))
        with self.assertRaises(ValueError):
            origins([no_phase])
        for delta in (dict(clock_bound=True),dict(clock_faults=1),dict(clock_video_phase=1),
                      dict(clock_audio_units=119),dict(clock_audio_units=6001)):
            with self.subTest(delta=delta),self.assertRaises(ValueError):
                origins([self.meta,dict(self.meta,**delta)])
        self.meta.update(clock_audio_units=1)
        with self.assertRaisesRegex(ValueError,'audio_range'):
            self.measure()

    def test_refuse_bad_source_sample_or_ambiguous_sequence(self):
        for key in ('changed','errors','missing','overflow','invalid'):
            with self.subTest(key=key),self.assertRaises(ValueError):
                join(dict(self.clock,**{key:1}),[self.meta],self.frames)
        for obj,col,bad in ((self.audio,0,498),(self.video,3,-2),(self.video,2,float('inf')),
                            (self.audio,1,True),(self.audio,2,None),(self.audio,3,55),(self.video,0,7),
                            (self.audio,1,100),(self.video,3,self.video[4][3])):
            good=obj[8][col]
            obj[8][col]=bad
            with self.subTest(col=col,bad=bad),self.assertRaises(ValueError):
                self.measure()
            obj[8][col]=good

    @patch('rtc_media_clock.audit')
    def test_against_locked_probe_and_receipt(self,base):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            (root/'sealed').mkdir()
            for f in ('sealed/rtc_media_clock.cjs','port.cjs'):
                (root/f).write_bytes(b'test')
            h=hashlib.sha256(b'test').hexdigest()
            sample=root/'run.clock.json'
            sample.write_text(json.dumps(self.clock),encoding='utf8')
            w=dict(clock_probe=h,harness=h,stats=dict(media=[self.meta]),
                   clock_file=hashlib.sha256(sample.read_bytes()).hexdigest())
            (root/'ab.jsonl').write_text(json.dumps(w),encoding='utf8')
            plan=dict(config='b4clock',arm='B',clock_probe=h,harness=h,media_clock='1')
            base.side_effect=lambda *_:dict(runs=[dict(run='run',status='ok')], checks=[dict(run='run',reason='')],
                                     frames=[dict(run='run',**f) for f in self.frames])
            result=audit_clocks(root,[plan])
            self.assertEqual(result['runs'][0]['clock_result'],'observed')
            self.assertNotIn('phase',json.dumps(result))
            self.assertEqual(len(result['clocks']),115)
            for delta in [dict(harness=''),dict(config='b4slice',media_clock='0',arm='A')]:
                with self.assertRaises(ValueError):
                    audit_clocks(root,[dict(plan,**delta)])
            self.assertEqual(result['checks'][0]['reason'],'')
            for kind in ('sparse','invalid'):
                with patch('rtc_media_clock.metrics',return_value=dict(clock_result=kind)):
                    flagged=audit_clocks(root,[plan])
                    self.assertEqual(flagged['runs'][0]['status'],'clock_review')
                    self.assertEqual(flagged['checks'][0]['reason'],'clock_'+kind)
            sample.write_bytes(b'{}')
            with self.assertRaisesRegex(ValueError,'changed'):
                audit_clocks(root,[plan])
            sample.unlink()
            self.assertEqual(audit_clocks(root,[plan])['checks'][0]['reason'],'clock_absent')
            base.side_effect=lambda *_:dict(runs=[dict(run='run',status='failed')],
                                            checks=[dict(run='run',reason='keep')])
            self.assertEqual(audit_clocks(root,[plan])['checks'][0]['reason'],'keep')
            base.side_effect=lambda *_:dict(runs=[dict(run='run',status='ok')],
                                            checks=[dict(run='wrong',reason='')])
            with self.assertRaisesRegex(ValueError,'order'):
                audit_clocks(root,[plan])

    def test_strict_comparison_rejects_low_coverage_and_mixed_conditions(self):
        row=dict(run='test',config='b4clock',slice_enabled='True',small_enabled='False',
                 pause_enabled='False',pause_kiosk='True',pause_vad='600',pause_barge='False',
                 margin_enabled='False',frames='115',mode='ordinary',
                 **{k:str(v) for k,v in self.measure().items()})
        verify_switch(row,'clock',True)
        for delta in (dict(clock_joined='100'),dict(clock_result='invalid'),dict(clock_total='111'),
                      dict(clock_signed_ms='nan'),dict(meter_result='observed'),dict(encoding_case='main')):
            with self.subTest(delta=delta),self.assertRaises(ValueError):
                verify_switch(dict(row,**delta),'clock',True)
        with self.assertRaises(ValueError):
            verify_switch(dict(row,clock_result='off',config='b4slice'),'clock',False)

    def test_offline_graph_uses_relative_clocks_only(self):
        import gzip
        from rtc_trial_report import attach_clocks
        rows=[dict(run='sample',**w) for w in join(self.clock,[self.meta],self.frames)]
        measurement=self.measure()
        with tempfile.TemporaryDirectory() as td:
            trace=Path(td)/'clocks.jsonl.gz'
            def emit(records,**changes):
                data={'sample':dict(row=dict(measurement,**changes))}
                trace.write_bytes(gzip.compress(''.join(json.dumps(w)+'\n' for w in records).encode()))
                attach_clocks(data,trace)
                return data['sample']['clock']
            rows[0].update(clock_audio_phase=666,ignored='omit')
            result=emit(rows)
            self.assertEqual(result['1-70'],[30.0,0,20.0,''])
            self.assertNotIn('omit',str(result))
            for records in (rows[:-1],rows+[rows[0]],[dict(rows[0],reason='unknown')]+rows[1:]):
                with self.assertRaises(ValueError):
                    emit(records)
            with self.assertRaises(ValueError):
                emit(rows,clock_result='off')
