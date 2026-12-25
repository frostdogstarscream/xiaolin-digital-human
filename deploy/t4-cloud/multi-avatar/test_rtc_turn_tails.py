import unittest
from rtc_turn_tails import paired_tail


def event(i):
    return dict(run='private', turn=i, arm='B', mode='ordinary', first_ms=1000+i*5,
                tail_to_stop_ms=500-i, stop_to_created_ms=100+i, created_to_pcm_ms=210+i*5,
                pcm_to_play_ms=120, notice_to_sound_ms=80, remainder_ms=-10)


class PairedTailTests(unittest.TestCase):
    def test_stages_use_the_same_turn_as_the_total(self):
        mid, p95, peak = paired_tail([event(i) for i in range(20, 0, -1)])
        self.assertEqual((mid['first_ms'], mid['tail_to_stop_ms']), (1052.5, 489.5))
        self.assertEqual((p95['first_ms'], p95['tail_to_stop_ms']), (1095, 481))
        self.assertEqual((peak['first_ms'], peak['tail_to_stop_ms']), (1100, 480))
        self.assertNotIn('private', repr([mid, p95, peak]))

    def test_single_row_and_mixed_groups(self):
        a = event(1)
        b = dict(event(2), arm='A')
        c = dict(event(3), mode='probe')
        self.assertEqual([r['count'] for r in paired_tail([a, b, c])], [1]*9)

    def test_invalid_evidence(self):
        for change in (dict(mode='text'), dict(first_ms=1200), dict(notice_to_sound_ms=True),
                       dict(remainder_ms=float('nan')), dict(turn=1)):
            with self.assertRaises(ValueError):
                paired_tail([event(1), dict(event(2), **change)])
