import unittest
from unittest.mock import patch

import rtc_notice_lab as lab


class NoticeLab(unittest.TestCase):
    def test_registered(self):
        rows = lab.plan()
        self.assertEqual([x['slot'] for x in rows], [f'W{i:02}' for i in range(40)])
        for mode in ('direct','udp','tcp','weak'):
            group = [r for r in rows if r['mode']==mode]
            self.assertEqual(''.join(r['arm'] for r in group),'ABABBABAAB')
            self.assertEqual([r['delay'] for r in group], [300]*6+[2400]*4)
        self.assertNotIn('year.pcm',lab.names())
        self.assertIn('card.mp4',lab.names())
        self.assertFalse(any('/' in name or '\\' in name for name in lab.names()))

    def test_silence_only(self):
        for item in lab.plan():
            args = lab.arguments(item)
            self.assertIsNone(args.clip)
            self.assertEqual(args.duration,14)
            self.assertEqual(args.arm,'slice')
            self.assertEqual(args.card.name,'card.mp4')
        with self.assertRaises(ValueError):
            lab.arguments(dict(lab.plan()[0],mode='udp'))
        with self.assertRaises(ValueError):
            lab.arguments(dict(lab.plan()[0],arm='B'))

    def test_no_claim_for_missing_or_contradictory_evidence(self):
        with self.assertRaises(ValueError):
            lab.review(lab.plan()[1],{})
        with patch.object(lab,'summarize',return_value={}):
            row = dict(arm='B',delay=300,begin=300,duration=10000,restored=True,
                       events=[],trace=[],reads=[],changed=1700,end=True)
            data = dict(notice=row,samples=[{}]*15)
            with self.assertRaises(ValueError):
                lab.review(lab.plan()[1],data)
            row.update(events=[{'at':6000}],trace=[{'event':'start'},{'event':'restored'}])
            with self.assertRaises(ValueError):
                lab.review(lab.plan()[1],data)

    def test_shadow_control_and_guard_decide_independently(self):
        state = dict(peer='connected',ice='completed')
        row = dict(arm='A',delay=300,begin=303,duration=10003,changed=1702,
                   initial=state,before=state,restored=True,end=True,transitions=[],
                   events=[dict(**state,frames=200,at=6001,lastFrame=9)],trace=[],reads=[],finalReads=0)
        self.assertEqual(lab.decision(lab.plan()[0],row)['retained'],0)
        trace = [dict(event=label,at=i) for label,i in zip(
            ['start','read','read','read','extended','reject','expire'],
            [0,4950,5350,5750,6000,6150,6150])]
        trace[-2]['reason'] = 'checking'
        row.update(arm='B',trace=trace,reads=[{}]*4,finalReads=4)
        row['events'][0]['at'] = 6150
        self.assertEqual(lab.decision(lab.plan()[1],row)['reason'],'checking')
        row.update(events=[],reads=[{}]*3,finalReads=3)
        row['trace'] = trace[:-2]+[dict(event='restored',at=10003)]
        self.assertEqual(lab.decision(lab.plan()[1],row)['retained'],1)
        row['finalReads'] = 4
        with self.assertRaises(ValueError):
            lab.decision(lab.plan()[1],row)
        row.update(finalReads=3,transitions=[dict(state,ice='checking')])
        with self.assertRaises(ValueError):
            lab.decision(lab.plan()[1],row)

    def test_native_incomplete_is_a_result(self):
        d = dict(transports=1,dtls='connected',nominated=True,pair='in-progress',
                 sent='positive',received='positive',peer='connected',local='udp',remote='udp')
        row = dict(relay='tcp',issues=['pair'],detail=d)
        self.assertTrue(lab.native(row,'tcp'))
        with self.assertRaises(ValueError):
            lab.native(row,'udp')
        with self.assertRaises(ValueError):
            lab.native(dict(row,issues=[]),'tcp')
