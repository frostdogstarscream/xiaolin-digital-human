from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from rtc_relay_audit import inspect_trace, verify
from rtc_voice_experiment import validate_artifacts
from test_rtc_relay_audit import trace


def stalled(case):
    if case == 'blocked':
        rows = trace('stay')[:4]
        rows[-1].pop('closedMs')
        rows[-1].pop('idleClose')
        rows[-1]['stalled'] = True
    else:
        rows = trace()
        rows[2]['closedMs'] += 2500
        for e in rows[3:]:
            if e['probe'] and e['tier']==1:
                e['stalled']=True
                e['closedMs']=e['ms']+2500
            else:
                for k in ('ms','allocatedMs','closedMs','readyMs','frameMs'):
                    if k in e:
                        e[k]+=2500
    return rows


class ProbeTiming(TestCase):
    def test_timeout_does_not_imply_an_upgrade(self):
        row=inspect_trace(stalled('blocked'),'blocked')
        self.assertFalse(row['issues'])
        self.assertEqual(row['pending_ms'],55450)
        self.assertEqual(row['final_route'],'tcp')
        self.assertIsNone(row['recovery_ms'])
        self.assertEqual(row['votes'],0)
        row=inspect_trace(stalled('bounded'),'bounded')
        self.assertFalse(row['issues'])
        self.assertEqual(row['timeout_min_ms'],2500)
        self.assertEqual(row['votes'],2)
        self.assertEqual(row['final_route'],'udp')
        self.assertEqual(row['recovery_ms'],2200)

    def test_rejects_wrong_fault_and_teardown(self):
        for case in ['bounded','blocked']:
            for i,k,v in [(0,'stalled',True),(3,'stalled',False),(3,'reflexiveMs',35100),
                          (3,'waiting',False),(3,'noStun',False),(3,'closedMs',35080)]:
                rows=stalled(case)
                rows[i][k]=v
                self.assertTrue(inspect_trace(rows,case)['issues'])
            self.assertTrue(inspect_trace(trace(),case)['issues'])
            self.assertTrue(inspect_trace(stalled(case),'recover')['issues'])
        for i,k,v in [(4,'allocatedMs',None),(4,'idleClose',False),
                      (5,'closedMs',67300+1100),(-1,'selected','tcp')]:
            rows=stalled('bounded')
            rows[i][k]=v
            self.assertTrue(inspect_trace(rows,'bounded')['issues'])

    def test_deadline_fixtures_not_accepted_as_a_normal_trial(self):
        with self.assertRaisesRegex(ValueError,'Unknown route'):
            verify(None,[dict(case='blocked')])
        with self.assertRaisesRegex(ValueError,'Wrong deadline'):
            verify(None,[dict(case='bounded',sha256='other',arm='A')],deadline=True)

    def test_two_materially_different_archives_must_match_their_assignment(self):
        with TemporaryDirectory() as path:
            root=Path(path)
            (root/'sealed').mkdir()
            for file in ('peizong_voice_test.cjs','rtc_trial_browser.cjs'):
                (root/'sealed'/file).write_bytes(b'test')
            script_id=sha256(b'test').hexdigest()
            trials=[]
            plan=[]
            for side in 'AB':
                (root/(side+'.zip')).write_bytes(side.encode())
                (root/(side+'.id')).write_text('build'+side,encoding='ascii')
                plan.append(dict(slot=side,status='locked',arm=side,config='b4upgrade',mode='relay',
                                 build='build'+side,sha256=sha256(side.encode()).hexdigest(),
                                 question_file=script_id,browser_file=script_id))
                trials.append(dict(variant='b4upgrade',mode='relay',build='build'+side,
                                   bench=script_id,browser_probe=script_id))
            validate_artifacts(root,plan,trials,separate_archives=True)
            with self.assertRaises(ValueError):
                validate_artifacts(root,plan,trials)
            for arm in ('','A','C'):
                bad=deepcopy(plan)
                bad[1]['arm']=arm
                with self.assertRaises(ValueError):
                    validate_artifacts(root,bad,trials,separate_archives=True)
