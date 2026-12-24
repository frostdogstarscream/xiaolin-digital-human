import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import rtc_voice_experiment as ve


class VoiceAuditTests(unittest.TestCase):
    def setUp(self):
        self.attempt = dict(key='123123123123', mode='ordinary', variant='b4slice',
                            build='abc', returncode=0, result={'transport': dict(trial='b3', slice_tcp=True)},
                            stats=dict(live_idle=True, trial_idle=True, model='flash'))
        self.plan = dict(slot='M01', config='b4slice', status='locked', mode='ordinary',
                         questions='6', model='flash', build='abc', tx_trace='0', yield_repeats='0')
        self.row = dict(slot='M01', run='123123123123-ordinary', questions=6, released=True,
                        route_ok=True, status='ok')

    def check(self, **overrides):
        copy = dict(self.attempt, **overrides)
        result = ve.add_checks({'runs': [dict(self.row)]}, [self.plan], [copy])
        self.assertNotIn('sensitive', json.dumps(result))
        return result['checks'][0], result['runs'][0]

    def test_missing_is_not_zero_or_a_pass(self):
        for err, reason in [('2 !== 1  undefined 371 {"counters":2}', 'split_input'),
                            ('2 !== 1  undefined 370 {}', 'incomplete'),
                            ('Wake missing the question about x', 'truncated_input'),
                            ('{"why":"InternalError"}','internal_error'),
                            ('{"why":"sensitive"}','incomplete')]:
            check, row = self.check(result={}, returncode=1, error=err)
            self.assertIsNone(row['questions'])
            self.assertIsNone(check['summary_count'])
            self.assertEqual(check['complete_summary'], 0)
            self.assertEqual(check['reason'], reason)
            self.assertNotEqual(row['status'], 'ok')

    def test_complete_results_still_require_valid_controls(self):
        self.assertIsNone(self.check()[0]['reason'])
        self.assertEqual(self.check(returncode=1)[0]['reason'], 'script_exit')
        self.assertEqual(self.check(parallel=True)[0]['reason'], 'guard_stop')
        self.assertEqual(self.check(stats=dict(self.attempt['stats'],model='other'))[0]['reason'], 'config_mismatch')
        self.assertEqual(self.check(result={'timingGaps':[1]})[0]['reason'], 'timing_gaps')
        self.assertEqual(self.check(result={'shortInputs':[2]})[0]['reason'], 'short_followup')
        self.row['questions'] = 5
        self.assertEqual(self.check()[0]['reason'], 'missing_turn')
        self.row.update(questions=6, released=False)
        self.assertEqual(self.check()[0]['reason'], 'release_check')
        self.row['route_ok'] = False
        self.assertEqual(self.check()[0]['reason'], 'route_review')

    def test_sealed_identity_hashes_and_count(self):
        with tempfile.TemporaryDirectory() as dirname:
            src = Path(dirname)
            (src/'sealed').mkdir()
            (src/'B.id').write_text('abc', encoding='ascii')
            for name, col in [('B.zip','sha256'),('sealed/rtc_trial_browser.cjs','browser_file'),
                              ('sealed/peizong_voice_test.cjs','question_file')]:
                (src/name).write_bytes(name.encode())
                self.plan[col] = hashlib.sha256(name.encode()).hexdigest()
            self.attempt.update(bench=self.plan['question_file'], browser_probe=self.plan['browser_file'])
            ve.validate_artifacts(src,[self.plan],[self.attempt])
            probe=src/'sealed/rtc_trial_voice.py'
            probe.write_bytes(b'meter')
            plan=dict(self.plan,voice_file=hashlib.sha256(b'meter').hexdigest())
            attempt=dict(self.attempt,voice_probe=plan['voice_file'])
            ve.validate_artifacts(src,[plan],[attempt])
            with self.assertRaises(ValueError):
                ve.validate_artifacts(src,[plan],[self.attempt])
            probe.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                ve.validate_artifacts(src,[plan],[attempt])
            for case in ([],[dict(self.attempt,build='other')],[dict(self.attempt,mode='idle')],
                         [dict(self.attempt,browser_probe='other')],[dict(self.attempt,variant='b4margin')]):
                with self.assertRaises(ValueError):
                    ve.validate_artifacts(src,[self.plan],case)
            with self.assertRaises(ValueError):
                ve.validate_artifacts(src,[self.plan]*2,[self.attempt]*2)
            (src/'B.zip').write_bytes(b'changed')
            with self.assertRaises(ValueError):
                ve.validate_artifacts(src,[self.plan],[self.attempt])

    def test_reject_unmatched_slot_and_guard_precedence(self):
        self.assertEqual(self.check(error='disconnected',stats={},result={})[0]['reason'],'connection_lost')
        self.assertEqual(self.check(error='{"why": "InternalError"}',parallel=True)[0]['reason'],'guard_stop')
        self.row['slot'] = 'M02'
        with self.assertRaises(ValueError):
            self.check()
