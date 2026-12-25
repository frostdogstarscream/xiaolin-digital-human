import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import rtc_lab_series as lab
import rtc_meter_audit as audit


def pair():
    def track(i,n):
        return dict(jitterBufferEmittedCount=i*n,concealedSamples=i*2,silentConcealedSamples=i,
                    removedSamplesForAcceleration=0,insertedSamplesForDeceleration=0)
    def moment(i):
        row=None
        if i:
            row=dict(playout_meter=1,playout_epoch=1,playout_sequence=2,playout_idle=1,
                playout_playing=1,audio_clock_hz=48000,playout_before_ms=60,
                playout_after_ms=60,audio_emitted=48000,video_emitted=50,audio_concealed=2,
                audio_silent=1,audio_removed=0,audio_inserted=0,audio_buffer_us=70000,
                audio_target_us=70000,audio_minimum_us=70000,video_buffer_us=70000,
                video_target_us=70000,video_minimum_us=70000,framesDecoded=50)
        gap=dict(enabled=True,calls=i+1,row=row,before=60,after=60,bytes=audit.size(row)if row else 0)
        return dict(audio=track(i,48000),video=track(i,50),gap=gap)
    return dict(samples=[moment(0),moment(1)])


def meter_rows(s,enabled=True):
    expected={kind+'_'+field:70 for kind in ('audio','video')for field in ('mean','target','minimum')}
    with patch.object(audit,'windows',return_value=[expected]):
        return audit.check_meter(s,audit.schedule()[int(enabled)])


class ReceiverMeterAudit(unittest.TestCase):
    def test_meter_arm_is_not_a_buffer_change(self):
        plans=lab.orders('S')
        self.assertEqual([p['mode']for p in plans[::4]],['clean','cluster','cluster','clean'])
        self.assertEqual(len(lab.names('S')),32)
        for i,p in enumerate(plans):
            self.assertEqual(p['slot'],f'S{i+1:02}')
            self.assertEqual(p['arm'],'ABBA'[i%4])
            self.assertEqual(lab.command('S',p)[-5:],['--condition',p['arm'],'--offset','0','--playout-meter'])
        for k in 'UQVHN':
            self.assertNotIn('--playout-meter',lab.command(k,lab.orders(k)[0]))
        stream=pair()
        with patch.object(audit,'evaluate',return_value={})as fn,patch.object(
                audit,'check_meter',return_value=[dict(calls=19,payload=400,extra=0)]*18):
            for p in plans:
                audit.score(stream,p)
                self.assertEqual(fn.call_args.args[1],dict(p,arm='A',config='A'))

    def test_single_report_follows_the_ordinal_and_cannot_borrow_trace_columns(self):
        s=pair()
        r=meter_rows(s)[0]
        self.assertEqual(r['payload']-r['extra'],audit.size(dict(framesDecoded=50)))
        for v in s['samples']:
            v['gap']['enabled']=False
        with self.assertRaises(ValueError):
            meter_rows(s,False)
        gap=s['samples'][1]['gap']
        gap.update(row=dict(framesDecoded=50),bytes=audit.size(dict(framesDecoded=50)))
        self.assertEqual(meter_rows(s,False)[0]['extra'],0)
        for k,v in [('calls',3),('enabled',None),('bytes',1)]:
            with self.subTest(k=k),self.assertRaises(ValueError):
                g=dict(gap,**{k:v})
                meter_rows(dict(samples=[s['samples'][0],dict(s['samples'][1],gap=g)]),False)

    def test_missing_inexact_or_falsified_counters_are_not_verified(self):
        for k,v in [('playout_sequence',10),('playout_meter',True),('playout_idle',0),
                    ('video_minimum_us',69998),('audio_emitted',0),('audio_removed',-1),
                    ('audio_target_us',None),('audio_clock_hz',16000),('playout_after_ms',120)]:
            s=pair()
            g=s['samples'][1]['gap']
            g['row'][k]=v
            g['bytes']=audit.size(g['row'])
            with self.subTest(k=k),self.assertRaises(ValueError):
                meter_rows(s)
        s=pair()
        s['samples'][1]['gap']['row']['video_minimum_us']=70001
        self.assertTrue(meter_rows(s))

    def test_pre_meter_recipe_is_for_read_only_replay(self):
        from hashlib import sha256
        files={'worker.py':'a'*64}
        previous=sha256(json.dumps(files,sort_keys=True).encode()).hexdigest()
        current={'worker.py':'b'*64}
        with tempfile.TemporaryDirectory()as tmp:
            root=Path(tmp)
            folder=root/'run01'
            folder.mkdir()
            seq=lab.orders('N')
            (folder/'plan.json').write_text(json.dumps(dict(files=files,plan=lab.wire(seq,'N'))))
            (folder/'N01.json').write_text(json.dumps(dict(slot='N01',rc=1)))
            with patch.object(lab,'prepare',return_value=(seq,current)),patch.dict(
                    lab.PRIOR_N,{'N':previous}),patch('rtc_gap_audit.audit',return_value=(
                    [dict(state='failed')],[dict(state='incomplete')]))as run:
                self.assertFalse(lab.audit('N',root,root/'test'))
                self.assertTrue(run.call_args.kwargs['settle'])
                with self.assertRaises(ValueError):
                    lab.progress('N',seq,current,[folder])
