import unittest

from rtc_proof_loopback import cases, verify


def fixture(mode='natural', refresh=True, ok=True):
    reads = [dict(nativeOK=True, active=True, attemptOK=mode=='natural', delta=0)]
    if refresh and mode != 'natural':
        reads.append(dict(nativeOK=True, active=True, attemptOK=True, delta=61))
    return dict(mode=mode, refresh=refresh, closed=1, requests=1, done=1, blocked=0,
                ok=ok, reason='confirmed' if ok else 'unverified', reads=reads)


class TestLoopChecks(unittest.TestCase):
    def test_registered_paths(self):
        jobs=list(cases())
        self.assertEqual(len(set(jobs)),16)
        for tier in (0,1):
            self.assertEqual(len([v for v in jobs if v[0]==tier]),8)
            self.assertIn((tier,'transient',True), jobs)
            self.assertIn((tier,'transient',False), jobs)

    def test_optional_selection_cases_require_a_real_mutation(self):
        jobs = list(cases(True))
        self.assertEqual(len(set(jobs)), 20)
        untouched = fixture()
        untouched['reads'][0]['modified'] = True
        self.assertEqual(verify(untouched), 'unexpected selection change')
        for mode in ('serial', 'missing'):
            for tier in (0, 1):
                self.assertIn((tier, mode, True), jobs)
            row = fixture(mode, ok=False)
            self.assertEqual(verify(row), 'selection')
            row['reads'][0]['modified'] = False
            row['reads'][1]['modified'] = True
            self.assertEqual(verify(row), '')
            self.assertEqual(verify(dict(row, ok=True)), 'decision')
            row['reads'][1]['nativeOK'] = False
            self.assertEqual(verify(row), 'ambiguous')

    def test_require_rejection_of_corrupt_report(self):
        for field in ('clock','bytes','alias','type'):
            self.assertEqual(verify(fixture(field,ok=False)), '')
            self.assertEqual(verify(fixture(field,ok=True)), 'decision')
            row=fixture(field,ok=False)
            row['reads'][-1]['nativeOK']=False
            self.assertEqual(verify(row),'ambiguous')

    def test_no_retry_without_switch_and_no_unverified_vote(self):
        self.assertEqual(verify(fixture('transient',False,False)), '')
        self.assertEqual(verify(fixture('transient',True,True)), '')
        x=fixture('transient',True,True)
        x['reads'].pop()
        self.assertEqual(verify(x),'reread')

    def test_observed_direct_first_read_miss_remains_a_miss(self):
        x=fixture(refresh=False,ok=False)
        x['reads'][0].update(nativeOK=False,attemptOK=False)
        self.assertEqual(verify(x),'')
        x['refresh']=True
        self.assertEqual(verify(x),'unresolved')
        x.update(ok=True,reason='confirmed',refresh=False)
        self.assertEqual(verify(x),'decision')

    def test_incomplete_evidence_blocks_success(self):
        for k,v in (('closed',2),('done',0),('blocked',1),('requests',2)):
            self.assertEqual(verify(dict(fixture(),**{k:v})),'scope')
        x=fixture()
        x['reads'][0]['active']=False
        self.assertEqual(verify(x),'connectivity')


if __name__ == '__main__':
    unittest.main()
