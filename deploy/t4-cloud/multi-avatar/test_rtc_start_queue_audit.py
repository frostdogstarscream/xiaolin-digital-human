"""Validate trial eligibility, local-only card quality and watchdog evidence."""
from copy import deepcopy
from unittest import TestCase

from rtc_first_interval import signal
from rtc_lab_guard import STAGES
from rtc_queue_card import selected
from rtc_start_queue_audit import actions, markers, pictures
from test_rtc_first_interval import observation


def trace():
    first, second, tx0, tx1 = observation()
    tx1['rate_first_us'] = 250_000
    live = dict(rate_updates=62, rate_feedback_us=1_800_000)
    startup = dict(decision=signal(first, second, tx0, tx1), action='applied',
                   hint=5_260_000, hint_us=1_450_000, hint_frame=59,
                   release='native', release_us=2_700_000, release_frame=122,
                   release_target=4_680_000, release_updates=11,
                   pictures=[dict(i=i, rate=5_260_000 if 60 <= i < 79 else 8_000_000)
                             for i in range(125)])
    return dict(samples=[first, second], sender=[tx0, tx1, live], startup=startup)


class AuditTests(TestCase):
    def test_inferred_signal_and_native_feedback(self):
        raw = trace()
        result = actions(raw, dict(arm='B'))
        self.assertEqual(result['hinted'], 1)
        self.assertEqual(result['first_equal'], 60)
        self.assertEqual(result['equal_rate_frames'], 19)
        self.assertEqual(result['elapsed_us'], 1250000)
        with self.assertRaises(ValueError):
            actions(raw, dict(arm='A'))
        for key, bad in (('release', 'expired'), ('hint', 5260001), ('hint_frame', 54),
                         ('release_updates', 64), ('release_us', 3000000), ('release_us', 1450001),
                         ('action', 'observe'), ('decision', {'reason': 'backlog'})):
            row = deepcopy(raw)
            row['startup'][key] = bad
            with self.assertRaises(ValueError):
                actions(row, dict(arm='B'))

    def test_timeout_and_no_crossing_feedback(self):
        raw = trace()
        raw['startup'].update(release='expired', release_target=8_000_000, release_updates=0)
        with self.assertRaises(ValueError):
            actions(raw, dict(arm='B'))
        raw['sender'][-1]['rate_feedback_us'] = 2_800_000
        self.assertEqual(actions(raw, dict(arm='B'))['release'], 'expired')
        raw['sender'][-1] = dict(rate_updates=0)
        self.assertEqual(actions(raw, dict(arm='B'))['native_updates'], 0)

    def test_stable_link_cannot_supply_hint(self):
        raw = trace()
        raw['samples'][0]['local'] = 'host'
        raw['startup']['decision'] = dict(reason='route')
        with self.assertRaises(ValueError):
            actions(raw, dict(arm='B'))
        raw['startup'] = dict(decision=dict(reason='route'), action='observe', pictures=[])
        for arm in 'AB':
            self.assertEqual(actions(raw, dict(arm=arm))['hinted'], 0)

    def test_reference_frames_and_misalignment(self):
        rows = [dict(i=i, key=int(i%100 == 0), rate=8000000 if i < 100 else 12000000, size=3054)
                for i in range(1000)]
        for i, r in enumerate(rows):
            if selected(i):
                r.update(psnr=40., center=38., ssim=.992, center_ssim=.983, uv=1.)
        result = pictures(rows)
        self.assertEqual(result['later_psnr'], 40.)
        self.assertEqual(result['later_keys'], 8)
        for shift in (rows[:-1], rows[::-1]):
            with self.assertRaises(ValueError):
                pictures(shift)
        for k, v in [('ssim', 1.1), ('size', True), ('uv', float('nan')), ('i', 10), ('rate', 0)]:
            bad = list(rows)
            bad[5] = dict(bad[5], **{k:v})
            with self.assertRaises(ValueError):
                pictures(bad)

    def test_bounded_trail_is_required_on_success(self):
        phases = [('boot', -1), ('material', -1), ('offer', -1), ('answer', -1), ('ice', -1)]
        phases += [(s, i) for i in range(21) for s in ('route', 'media')]
        phases += [(s, 20) for s in ('clock', 'close', 'released', 'written')]
        events = [dict(stage=s, sample=n, elapsed_ms=i*300) for i, (s, n) in enumerate(phases)]
        self.assertTrue(all(e['stage'] in STAGES for e in events))
        row = dict(milestones=events, rc=0, elapsed=40)
        self.assertEqual(markers(row)['last_stage'], 'written')
        events.pop()
        with self.assertRaises(ValueError):
            markers(row)
        row['rc'] = 124
        self.assertEqual(markers(row)['last_stage'], 'released')
        events[1]['sample'] = 0
        with self.assertRaises(ValueError):
            markers(row)
