import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

import rtc_standby_groups as groups


def series():
    return [dict(slot=f'RG{n+8:02}', arm=a, case='direct', block='G1-1', position=str(n+1), phase='main',
                 gate='measured', transitions=1, route='direct', outcome='as_planned',
                 last_freezes=0, switch_gap_ms=3050+n, steady_fps=49.72, window_fps=47.9)
            for n, a in enumerate('ABBA')]


def report():
    return dict(events=[dict(frameMs=200, closedMs=3000, probe=False),
                        dict(probe=True, ms=2000), dict(ms=4920, readyMs=5800, frameMs=6200)],
                frames=[[n, 1000 + 20*n] for n in range(100)] + [[1, 6200]])


class StandbyGroups(unittest.TestCase):
    def test_timing(self):
        self.assertEqual(groups.timing(report()), dict(
            old_frames=100, old_age_ms=20, old_max_gap_ms=20, old_hz=49.5,
            reopen_ms=1920, negotiate_ms=880, first_frame_ms=400))

    def test_old_tail_and_no_media(self):
        r = report()
        r['frames'] = r['frames'][:50]
        self.assertEqual(groups.timing(r)['old_max_gap_ms'], 1020)
        r['frames'] = []
        m = groups.timing(r)
        self.assertNotIn('old_age_ms', m)
        self.assertNotIn('old_hz', m)
        self.assertEqual(m['old_max_gap_ms'], 2000)
        r['events'].pop()
        self.assertEqual(groups.timing(r), {})

    def test_timing_violations(self):
        for key, v in [('ms', 2999), ('readyMs', 6201), ('frameMs', True)]:
            r = report()
            r['events'][-1][key] = v
            with self.assertRaisesRegex(ValueError, 'timing'):
                groups.timing(r)

    def test_preserve_failures(self):
        block = series()
        block[0].update(transitions=0, switch_gap_ms=0, route='tcp', outcome='retained_unverified')
        row = groups.summarize(block)
        self.assertEqual(row['A_upgraded'], 1)
        self.assertEqual(row['A_unverified'], 1)
        self.assertEqual(row['A_switch_gap_ms'], 3053)
        self.assertEqual(row['B_switch_gap_ms'], 3051.5)
        self.assertEqual(row['A_routes'], 'tcp direct')
        block[3]['switch_gap_ms'] = 0
        self.assertNotIn('A_switch_gap_ms', groups.summarize(block))
        block[3].update(gate='review')
        self.assertEqual(groups.summarize(block), dict(
            complete=0, block='G1-1', case='direct', order='ABBA', excluded='RG11'))

    def test_counter_coverage_and_order(self):
        block = series()
        block[1]['last_freezes'] = None
        self.assertNotIn('B_last_freezes', groups.summarize(block))
        for key, value in [('arm', 'A'), ('phase', 'pilot'), ('position', '3'),
                           ('slot', 'RG08'), ('case', 'held')]:
            with self.subTest(key=key):
                b = series()
                b[1][key] = value
                with self.assertRaises(ValueError):
                    groups.summarize(b)

    def test_negative_controls(self):
        for case in ('blink', 'rollback', 'held', 'second'):
            b = series()
            for r in b:
                r.update(case=case, route='tcp', transitions=int(case in ('rollback', 'second')))
            result = groups.summarize(b)
            self.assertEqual(result['B_upgraded'], 0)
            self.assertEqual(result['A_rollback'], 2*int(case == 'rollback'))
            self.assertEqual(result['B_unexpected_blink'], 0)
            if case == 'blink':
                b[0]['transitions'] = 1
                self.assertEqual(groups.summarize(b)['A_unexpected_blink'], 1)

    def test_pin_mismatch(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p/'pinned.json').write_bytes(b'{}')
            with self.assertRaisesRegex(ValueError, 'pin'):
                groups.seals(p)

    def test_sources_independently_bound(self):
        pins = dict(driver='d', edge='e', fixtures={'N': 'f'}, remote={'N': 'r'})
        start = dict(driver='d', fixture='f', remote='r', mode='b4upgrade', turn_mode='media-only-v2')
        r = dict(series()[0], slot='RN06', transitions=0, case='blink', extra='private')
        data = dict(id=start, line=r, nic=dict(edge='e'),
                    browser=dict(report=dict(serverMatch=True, events=[dict(frameMs=200)])))
        with TemporaryDirectory() as tmp, patch.object(groups, 'content', side_effect=lambda _, k: data[k]), \
                patch.object(groups, 'read', return_value=r):
            p = Path(tmp)
            self.assertEqual(groups.evaluate(p, r, pins)['gate'], 'missing')
            (p/r['slot']).mkdir()
            clean = groups.evaluate(p, r, pins)
            self.assertEqual(clean['gate'], 'measured')
            self.assertNotIn('extra', clean)
            self.assertNotIn('edge', clean)
            for key in ('mode', 'remote', 'driver', 'turn_mode', 'fixture'):
                with patch.dict(start, {key: 'other'}):
                    self.assertEqual(groups.evaluate(p, r, pins)['reason'], 'identity')
            data['line'] = dict(r, gate='missing')
            self.assertEqual(groups.evaluate(p, r, pins)['reason'], 'line')


if __name__ == '__main__':
    unittest.main()
