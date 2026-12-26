from unittest import TestCase

from rtc_first_interval_audit import classify, tally, eligible
from test_rtc_first_interval import observation


def suite():
    return [dict(series='validation', mode=m, state='measured', probe=0,
                 reason=('backlog' if m in ('rate_only', 'weak') and i else 'stable'))
            for m in ('udp', 'tcp', 'rate_only', 'weak') for i in (0, 1)]


class ReviewTests(TestCase):
    def test_only_measured_and_only_first_two_samples(self):
        x, y, first, second = observation()
        slots = [dict(slot=str(i), group='0' if not i else '1', mode='weak', arm='A', fault='both', state=s)
                 for i, s in enumerate(('measured', 'partial', 'failed', 'missing'))]
        records = {'0': dict(data=dict(samples=[x, y, None], sender=[first, second, None]))}
        rows = classify(slots, records, 'validation')
        self.assertEqual([r['reason'] for r in rows], ['backlog']+['unmeasured']*3)
        self.assertEqual(tally(rows)[0]['scheduled'], 3)
        self.assertIsNone(tally(rows)[0]['percent'])
        self.assertFalse(eligible(rows))

    def test_boundary_and_unconfirmed_in_denominator(self):
        rows = suite()
        self.assertTrue(eligible(rows))
        rows[-2]['reason'] = 'unconfirmed'
        self.assertEqual(tally(rows)[-1]['percent'], 50.)
        rows[-1]['reason'] = 'unconfirmed'
        self.assertFalse(eligible(rows))

    def test_validation_only_and_no_false_positive(self):
        rows = suite()
        train = [dict(r, series='calibration', reason='backlog') for r in rows]
        self.assertFalse(eligible(train))
        self.assertTrue(eligible(rows + train))
        rows[0]['reason'] = 'backlog'
        self.assertFalse(eligible(rows + train))
        rows[0]['probe'] = 1
        self.assertFalse(eligible(rows))

    def test_missing_and_invalid_are_not_negative_evidence(self):
        for field, value in (('state', 'missing'), ('reason', 'invalid')):
            rows = suite()
            rows[0][field] = value
            self.assertFalse(eligible(rows))
        self.assertFalse(eligible(suite()[:-2]))
        self.assertFalse(eligible(suite()+[dict(suite()[0], probe=1, state='failed')]))
