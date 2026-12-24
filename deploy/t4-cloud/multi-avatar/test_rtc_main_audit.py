import unittest
from rtc_main_audit import check_decode, classify
from compare_rtc_trials import verify_switch


class MainAudit(unittest.TestCase):
    client=dict(answer='4d002a',received='4d001f',pt=120,mode=1,width=1080,height=1920,
                repaired=True,decoded=1400,keyFrames=14,decoder='FFmpeg')
    evidence=dict(status='bound',headers=14,failures=0,target=6800000)

    def test_qualify_both_arms_and_fallback(self):
        control={**self.client,'answer':'42002a','received':'42001f'}
        for case, client, server in [('baseline',control,None), ('main',self.client,self.evidence),
               ('fallback',control,dict(status='client',headers=0,failures=0,target=None))]:
            m=classify(case,client,server)
            self.assertEqual(m['encoding_check'],'ok')
            row={k:str(v)if v is not None else ''for k,v in m.items()}
            row.update(run='test',config='b4slice' if case=='baseline' else 'b4main',mode='ordinary',
                       slice_enabled='True',pause_enabled='False',small_enabled='False',
                       pause_vad='600',pause_kiosk='True',pause_barge='False',margin_enabled='False')
            if case=='fallback':
                with self.assertRaises(ValueError): verify_switch(row,'main',True)
            else:
                verify_switch(row,'main',case=='main')
                with self.assertRaises(ValueError):
                    verify_switch({**row,'encoding_rtx':'False'},'main',case=='main')

    def test_bad_receiver_missing_encoder_or_swapped_profiles(self):
        for k,v in [('answer','42002a'),('received','42002a'),('pt',91),('width',720),('mode',0),
                    ('height',1080),('keyFrames',0),('decoded',1),('repaired',False),('answer','unknown')]:
            r=classify('main',{**self.client,k:v},self.evidence)
            self.assertNotEqual(r['encoding_check'],'ok')
        for k,v in [('status','encoder'),('target',8000000),('headers',0),('failures',1)]:
            r=classify('main',self.client,{**self.evidence,k:v})
            self.assertNotEqual(r['encoding_check'],'ok')

    def test_preflight_gate_recomputes_timings(self):
        run=dict(mode='realtime',wrong=0,frames=250,elapsedMs=4990,p95Ms=7,maxMs=72,late=1)
        report=dict(codec='avc1.4d402a',width=1080,height=1920,fps=50,sha256='fixture',browser='Edge',
                    rounds=[{**run,'mode':'capacity'},{**run},{**run}])
        check_decode(report,'fixture')
        for k,v in [('frames',249),('wrong',1),('p95Ms',25),('maxMs',150),('late',3),('elapsedMs',4000)]:
            with self.subTest(k=k),self.assertRaises(ValueError):
                check_decode({**report,'rounds':report['rounds'][:2]+[{**run,k:v}]},'fixture')
