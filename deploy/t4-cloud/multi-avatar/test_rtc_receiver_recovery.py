import unittest
from rtc_receiver_recovery import eligibility, proximity, timeline


def trace(duration=24500, gap_at=3000, gap=260):
    frames = []
    for n, t in enumerate(range(200, duration, 20), 1):
        extra = gap if t >= gap_at else 0
        frames.append(dict(frame=n, presentation_ms=t+extra, received_ms=t-100+extra,
                           display_ms=t+20+extra, decode_ms=3))
    return frames


def gaps(frames):
    for a, b in zip(frames, frames[1:]):
        if b['frame'] <= a['frame']:
            continue
        x, y = a['received_ms'], b['received_ms']
        rx = y-x if None not in (x, y) and y >= x else None
        dt = b['presentation_ms']-a['presentation_ms']
        if dt > 120 or (rx is not None and rx >= 140):
            yield dict(frame=b['frame'], presentation_ms=b['presentation_ms'], present_gap_ms=dt,
                       receive_gap_ms=rx, skipped=b['frame']-a['frame']-1, evidence='no_arrivals')


class PairTests(unittest.TestCase):
    def run_trace(self, frames):
        return timeline(frames, list(gaps(frames)), {'left': 3, 'right': -3})

    def test_exact_wait_changes(self):
        f = trace()
        for row in f[141:]:
            row['received_ms'] -= 15
        summary, pairs, follow = self.run_trace(f)
        self.assertEqual((summary['primary'], summary['long_primary']), (1, 1))
        self.assertEqual(pairs[0]['notice'], 'not_observed')
        self.assertEqual(pairs[0]['rank'], 1)
        self.assertEqual([r['delta_ms'] for r in follow], [15, 15, 15])
        self.assertEqual({r['baseline_ms'] for r in follow}, {100})

    def test_skipped_callbacks_and_negative_wait_are_not_primary(self):
        for field, value, result in [('frame', 142, 'skipped'), ('received_ms', None, 'missing'),
                                     ('received_ms', 3361, 'negative_wait'),
                                     ('received_ms', 2100, 'reversed')]:
            with self.subTest(result=result):
                f = trace()[:141]
                f[-1][field] = value
                summary, pairs, follow = self.run_trace(f)
                self.assertEqual(pairs[0]['group'], result)
                self.assertEqual(summary['primary'], 0)
                self.assertEqual(follow, [])

    def test_gaps_never_paired_across_resets(self):
        f = trace(6000) + trace(3500, 700)
        s, pairs, follow = self.run_trace(f)
        self.assertEqual((s['resets'], s['primary'], [p['rank'] for p in pairs]), (1, 2, [1, 2]))
        self.assertEqual([w['status'] for w in follow],
                         ['measured', 'reset_after', 'reset_after']+['reset_before']*3)

    def test_second_disruption_censors_first(self):
        rows = trace()
        for row in rows[192:]:
            row['received_ms'] += 240
            row['presentation_ms'] += 240
        s, _, follow = self.run_trace(rows)
        self.assertEqual(s['primary'], 2)
        self.assertEqual([r['status'] for r in follow], ['new_gap']*3 + ['prior_gap']*3)
        self.assertTrue(all(r['delta_ms'] is None for r in follow))

    def test_end_and_insufficient_density_not_zero(self):
        f = trace(6000)
        _, _, follow = self.run_trace(f)
        self.assertEqual([w['status'] for w in follow], ['measured', 'end', 'end'])
        for r in f[160:200]:
            r['received_ms'] = None
        _, _, follow = self.run_trace(f)
        self.assertEqual(follow[0]['status'], 'coverage')
        self.assertIsNone(follow[0]['delta_ms'])

    def test_received_but_masked_by_previous_wait(self):
        f = trace(3100, 3000, 80)
        for r in f:
            r['presentation_ms'] += 150
            if r['frame'] >= 141:
                r['received_ms'] += 120
        s, events, _ = self.run_trace(f)
        self.assertEqual((s['primary'], s['long_primary']), (1, 0))
        self.assertEqual((events[0]['present_gap_ms'], events[0]['receive_gap_ms']), (100, 220))

    def test_event_alignment_proof(self):
        f = trace()
        for evidence in [[], list(gaps(f))*2, [dict(next(gaps(f)), frame=1)]]:
            with self.assertRaises(ValueError):
                timeline(f, evidence, {})

    def test_quiet_trace(self):
        s, e, w = self.run_trace(trace(gap=0))
        self.assertEqual((s['primary'], e, w), (0, [], []))

    def test_clock_edges_and_full_observation(self):
        bounds = dict(left=10003, right=9997)
        for at, expected in [(500, 'outside_coverage'), (1996, 'other'), (2000, 'uncertain'),
                             (2003, 'near'), (6997, 'near'), (7000, 'uncertain'),
                             (7004, 'other'), (11500, 'outside_coverage')]:
            with self.subTest(at=at):
                self.assertEqual(proximity(at, bounds, (10000, 25000, [16000]))[0], expected)
        self.assertEqual(proximity(5000, bounds, (10000, 25000, []))[0], 'no_notices')

    def test_only_verified_direct_sessions(self):
        r = dict(status='ok', parallel=0, released=True, overflow=0, entry=6445,
                 model='qwen-audio-3.1-realtime-flash', route_ok=1, route_before=12, route_after=12,
                 peer_stable=1, ice='prflx', protocol='udp', nic_verdict='measured')
        s = dict(restart=0, trial_idle=True, live_idle=True)
        p = dict(required_route='direct_udp', period_ms='50')
        self.assertEqual(eligibility(r, p, s, False), 'inspect')
        self.assertEqual(eligibility(r, p, s, True), 'timing_review')
        self.assertEqual(eligibility(r, dict(p, period_ms='1000'), s, False), 'coarse_control')
        for k in list(r):
            broken = r.copy()
            del broken[k]
            self.assertNotEqual(eligibility(broken, p, s, False), 'inspect')
        self.assertEqual(eligibility(r, p, dict(s, live_idle=False), False), 'session_review')


if __name__ == '__main__':
    unittest.main()
