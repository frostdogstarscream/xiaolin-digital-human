import unittest
from unittest.mock import patch

import rtc_standby_votes as v
from test_rtc_refresh_audit import probe, read
from test_rtc_standby_gaps import stream


def fixture():
    frames, peers = stream()
    peers[0]['selected'] = 'tcp'
    events = []
    for t in (2000, 7500):
        events.append(dict(data=False, probe=True, ms=t, closedMs=t+20))
        p = probe(read(state='in-progress'), read(165))
        for k in ('ms', 'closedMs', 'proofMs', 'checkedMs', 'answerMs'):
            p[k] += t
        for r in p['reads']:
            r['at'] += t
        events.append(p)
    return dict(frames=frames, events=events), dict(arm='B', case='direct', checks=2, accepted=2,
                                                     held=0, recovered=2, refreshed=2, initial_missing=2), peers


class ProbeEvidence(unittest.TestCase):
    def test_retry_distinguished_from_first_complete(self):
        report, row, peers = fixture()
        del report['frames'][47:53]  # 1940..2220 contains boundary at 2000
        probes, windows = v.check(report, row, peers)
        self.assertEqual(len(probes), 2)
        self.assertEqual(probes[0], dict(cycle=1, vote=1, tier=1, reads=2, elapsed_ms=146, accepted=1,
                                         initial='in-progress', final='complete', first_ms=80, extra_ms=65))
        self.assertEqual(windows[0], dict(cycle=1, votes=1, confirmed=1, duration_ms=166,
                                           before_gap_ms=60, during_gap_ms=166,
                                           before_edge_ms=0, during_edge_ms=0))
        self.assertEqual(windows[1]['during_gap_ms'], 0)

    def test_retry_exhausted_or_disabled_never_called_recovered(self):
        p = probe(read(state='in-progress'), ok=False, active=False)
        a = v.votes(p, dict(arm='A', case='direct'), 1, 1)
        self.assertEqual((a['initial'], a['final'], a['extra_ms'], a['accepted']),
                         ('in-progress', 'in-progress', 0, 0))
        p = probe(*(read(t, rx=0) for t in (100, 160, 240, 360)), ok=False)
        b = v.votes(p, dict(arm='B', case='direct'), 2, 1)
        self.assertEqual((b['reads'], b['extra_ms'], b['final'], b['accepted']), (4, 260, 'rx_zero', 0))

    def test_held_probe_is_a_timeout_without_read_times(self):
        p = probe(read(), ok=False)
        del p['checkedMs'], p['twoWay']
        p.update(held=True, reads=[], reason='timeout', closedMs=2520, proofMs=2525)
        r = v.votes(p, dict(arm='B', case='held'), 2, 1)
        self.assertEqual((r['reads'], r['initial'], r['final'], r['elapsed_ms']), (0, 'held', 'held', 2500))
        self.assertNotIn('first_ms', r)
        self.assertNotIn('extra_ms', r)

    def test_no_release_time_charged_to_regular_stalls(self):
        g = [(10, 250, 'old'), (300, 540, 'switch'), (900, 1200, 'new')]
        self.assertEqual(v.clip(g, 100, 325), (150, 25))
        self.assertEqual(v.clip(g, 250, 300), (0, 0))
        self.assertEqual(v.clip([(100, 450, 'unresolved')], 50, 300), (0, 200))

    def test_fails_closed_on_inconsistent_order_scope_or_summary(self):
        report, row, peers = fixture()
        for name in ('checks', 'accepted', 'held', 'initial_missing', 'refreshed', 'recovered'):
            with self.assertRaises(ValueError):
                v.check(report, dict(row, **{name: 3}), peers)
        for start in (100, 1000, 2100):
            copy, row, peers = fixture()
            copy['events'][0]['ms'] = start
            with self.assertRaises(ValueError):
                v.check(copy, row, peers)
        report['events'][0], report['events'][1] = report['events'][1], report['events'][0]
        with self.assertRaises(ValueError):
            v.check(report, row, peers)

    def test_never_export_arbitrary_fields(self):
        p = dict(probe(read()), identifier='not-a-field')
        self.assertNotIn('not-a-field', v.votes(p, dict(arm='B', case='direct'), 2, 1).values())
        for bad in (dict(p, tier=True), probe(read(state='not-a-field')), probe(read(address='not-a-field'))):
            with self.assertRaises(ValueError):
                v.votes(bad, dict(arm='B', case='direct'), 2, 1)

    def test_preserve_unmeasured_slots_without_inventing_probes(self):
        row = dict(zip(v.BASIC, ('RG00', 'pilot', '0', '1', 'direct', 'A')), gate='review')
        with patch.object(v, 'seals', return_value={}), patch.object(v, 'schedule', return_value=[row]), \
                patch.object(v, 'evaluate', return_value=dict(row, reason='internal')):
            self.assertEqual(list(v.review(None, None)), [([row], [row])])


if __name__ == '__main__':
    unittest.main()
