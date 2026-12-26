import copy
import unittest

from rtc_speech_audit import ACTIVE, MASKS, control_ok, decode
from rtc_speech_lab import PROBES, SpeechTrial, anchor, masked, plan


def trace(mute):
    return dict(reads=2001, spanUs=20_000_000, early=0, late=0, longestUs=10000,
                active=list(ACTIVE),
                speech=[[None if mute and ms in cut else [0, 950] for ms in ACTIVE] for cut in MASKS])


def check(data, mute=True):
    stats, _, _ = decode(data, mute)
    return control_ok(dict(state='measured', arm='B', mode='direct',
                           phrase='masked' if mute else 'original', **stats))


class DecodedSpeech(unittest.TestCase):
    def test_control_counts_and_all_opportunities(self):
        for mute in (False, True):
            t = trace(mute)
            s, rows, windows = decode(t, mute)
            self.assertEqual(len(rows), 6)
            self.assertEqual(len(windows), 300)
            self.assertEqual(s['fragments'], 238 if mute else 300)
            self.assertEqual(s['unmatched'], 0)
            self.assertTrue(check(t, mute))
            if mute:
                self.assertEqual([r['matched'] for r in rows], [50, 46, 46, 46, 0, 50])
                self.assertIsNone(rows[4]['p50'])

    def test_cut_controls_may_not_match(self):
        self.assertFalse(check(trace(False)))
        for index in range(1, 5):
            t = trace(True)
            t['speech'][index][ACTIVE.index(MASKS[index][0])] = [0, 860]
            self.assertFalse(check(t))

    def test_timing_and_completeness_are_separate(self):
        t = trace(False)
        t['speech'][0][5:17] = [None]*12
        self.assertTrue(check(t, False))
        t['speech'][0][17] = None
        self.assertFalse(check(t, False))
        t = trace(True)
        t['spanUs'] -= 81_000
        self.assertFalse(check(t))
        t = trace(True)
        t['speech'][0][0] = None
        self.assertFalse(check(t))
        self.assertFalse(control_ok(dict(state='partial')))

    def test_payload_is_closed(self):
        for k, value in (('raw', []), ('active', [False]*50), ('speech', []),
                         ('early', True), ('late', 4000), ('reads', 0), ('spanUs', 0),
                         ('longestUs', 19000)):
            with self.subTest(key=k), self.assertRaises(ValueError):
                decode(dict(trace(False), **{k: value}), False)

    def test_position_and_score(self):
        for entry in ([False, 900], [0, 699], [0, True], [0, 1001], [0.0, 700],
                      [-19201, 940], [19201, 940], [-300, 840], [7510, 872], [0, 850, 0]):
            t = trace(False)
            t['speech'][0][1] = entry
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                decode(t, False)
        t = trace(False)
        t['speech'][0][:] = [[19200, 950]] * 50
        with self.assertRaises(ValueError):
            decode(t, False)

    def test_arm_and_order_are_locked(self):
        order = plan()
        self.assertEqual([r['slot'] for r in order if r['phrase'] == 'masked'], ['C002'])
        main = order[len(PROBES):]
        self.assertEqual(''.join(r['arm'] for r in main), 'ABBA'*16)
        self.assertEqual(len(main), 64)
        self.assertEqual([r['mode'] for r in main[:32]], [r['mode'] for r in main[32:][::-1]])
        for item in order:
            self.assertEqual(anchor(item)['arm'], 'A')
            self.assertEqual(SpeechTrial(item).observe, item['arm'] == 'B')
        changed = copy.copy(order[7])
        changed['phrase'] = 'masked'
        with self.assertRaises(ValueError):
            SpeechTrial(changed)
        with self.assertRaises(ValueError):
            masked(bytes(98344))
