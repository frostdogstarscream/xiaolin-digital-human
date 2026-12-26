import unittest

import rtc_entry_audit as a


def make():
    t = list(range(20, 3401, 20))
    sent = [[i, tick+240] for i, tick in enumerate(t)]
    return dict(ms=20, period=100, scenario='flow', confirmed=260, beforeCut=None, cut=None,
                ticks=t, deliveries=sent, frames=108, issues=[], sendCalls=0,
                state={'peak': 260, 'reason': ''})


def score(r, scenario='flow', issues=None):
    return a.score('dev', 'main', 0, r, (20, 100, scenario), issues or [])


class TestTimingReview(unittest.TestCase):
    def test_latency_against_actual_worklet(self):
        r = make()
        r['ticks'] = [x+7 for x in r['ticks']]
        v = score(r)
        self.assertEqual((v['first_lag_ms'], v['max_lag_ms'], v['min_spacing_ms']), (233, 233, 20))
        self.assertEqual((v['exact_clips'], v['first_clip_lag_ms'], v['second_clip_lag_ms']),
                         (1, 233, 233))

    def test_equal_rounded_input_is_allowed(self):
        r = make()
        r['ticks'][5] = r['ticks'][4]
        v = score(r)
        self.assertEqual((v['max_lag_ms'], v['exact_clips']), (260, 1))

    def test_dropped_before_end_is_not_exact(self):
        r = make()
        r['deliveries'] = r['deliveries'][:48]
        r['state']['reason'] = 'capacity'
        r['issues'] = ['flow']
        v = score(r, issues=['flow'])
        self.assertEqual((v['issues'], v['exact_clips']), ('flow', 0))
        self.assertNotIn('second_clip_lag_ms', v)

    def test_post_intervention_includes_the_same_millisecond(self):
        r = make()
        r.update(scenario='identity', cut=380, beforeCut=6, deliveries=r['deliveries'][:12])
        self.assertEqual(score(r, 'identity')['after_cut'], 6)
        r['beforeCut'] = 8
        with self.assertRaisesRegex(ValueError, 'cut'):
            score(r, 'identity')

    def test_invalid_sequence_and_missing_confirmation(self):
        for change in ('lost', 'repeated', 'bool', 'missing'):
            with self.subTest(change=change):
                r = make()
                if change == 'lost':
                    del r['deliveries'][3]
                if change == 'repeated':
                    r['deliveries'][3][0] = 2
                if change == 'bool':
                    r['deliveries'][1][0] = True
                if change == 'missing':
                    r['confirmed'] = None
                with self.assertRaises(ValueError):
                    score(r)

    def test_no_relabelling_or_injection_into_table(self):
        for key, value in [('scenario', 'track'), ('period', 80), ('issues', ['flow']),
                           ('sendCalls', 'no'), ('frames', None)]:
            with self.subTest(field=key), self.assertRaises(ValueError):
                score({**make(), key: value})
        r = make()
        r['state']['reason'] = '=untrusted'
        with self.assertRaisesRegex(ValueError, 'reason'):
            score(r)


if __name__ == '__main__':
    unittest.main()
