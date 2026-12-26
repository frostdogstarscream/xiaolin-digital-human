import struct
from types import SimpleNamespace as NS
import unittest

from rtc_history_audit import account, distribution
from rtc_history_lab import ObservedLoss, HistoryTrial, PROBES, plan
from rtc_repair_series import register, specification


class HistoryReview(unittest.TestCase):
    def setUp(self):
        self.loss = ObservedLoss('light')
        self.loss.bind(NS(_ssrc=1), NS(_ssrc=2, _rtx_ssrc=3))
        self.loss.begin(100)
        for seq in (65534, 65535, 0, 1, 2, 3, 4, 5):
            self.assertTrue(self.loss.discard(102, struct.pack('!BBHII', 128, 101, seq, 0, 2)))
        self.loss.record(102.15, 65535, 44, True)
        self.loss.record(102.25, 65535, 644, False)
        self.loss.record(102.26, 65535, 659, False)
        self.loss.record(102.27, 0, 901, False)
        self.loss.record(102.28, 0, 920, False)
        self.loss.record(102.29, 88, 960, True)
        self.loss.record(102.30, 1, 1200, False)
        self.base = dict(removed=8, nack_requests=7, history_misses=5, budget_first=2)
        self.item = dict(fault='light')

    def assess(self):
        return account(self.loss.finish(), self.item, self.base, self.loss.events)

    def test_split_misses(self):
        out = self.assess()
        self.assertEqual(out['initial_hit'], 1)
        self.assertEqual(out['initial_missing'], 2)
        self.assertEqual(out['repeat_missing'], 3)
        self.assertEqual(out['missing_after_hit'], 2)
        self.assertEqual(out['never_requested'], 5)
        self.assertEqual(out['other_requests'], 1)
        self.assertEqual(out['first_age_p95'], 1199)
        self.assertEqual(out['first_ms_p95'], 300)
        self.assertEqual(out['extended_first'], 1)
        self.assertEqual(out['late_first'], 1)
        trace = self.loss.finish()
        self.assertEqual(trace['packets'][1]['first_age'], 45)
        self.assertFalse(any('seq' in field or 'stream' in field for field in trace['packets'][0]))

    def test_observation_ends_at_last_window(self):
        result = self.assess()
        self.loss.record(123, 3, 4000, False)
        self.assertEqual(self.assess(), result)

    def test_conflicting_reuse(self):
        self.loss.discard(102.4, struct.pack('!BBHII', 128, 101, 0, 0, 2))
        with self.assertRaises(ValueError):
            self.assess()

    def test_window_mismatch(self):
        self.base['nack_requests'] += 1
        with self.assertRaises(ValueError):
            self.assess()

    def test_miss_undercount(self):
        self.base['history_misses'] -= 1
        with self.assertRaises(ValueError):
            self.assess()

    def test_relabelled_repeat(self):
        self.loss.packets[65535][1]['first_hit'] = 0
        with self.assertRaises(ValueError):
            self.assess()

    def test_impossible_delay(self):
        self.loss.packets[65535][1]['first_ms'] = 10000
        with self.assertRaises(ValueError):
            self.assess()

    def test_unreported_crossing(self):
        self.loss.packets[0][1]['extended'] = 0
        with self.assertRaises(ValueError):
            self.assess()

    def test_no_latency_for_unrequested(self):
        self.assertIsNone(distribution([]))
        self.assertEqual(distribution(list(range(100, 0, -1))), 95)

    def test_schedule(self):
        self.assertNotEqual(register('history'), register())
        self.assertNotEqual(specification('history')[0], specification('budget')[0])
        cases = plan()
        self.assertEqual(len(cases), len(set(p['slot'] for p in cases)))
        main = cases[len(PROBES):]
        self.assertEqual(len(main), 112)
        order = []
        for i in range(0, len(main), 4):
            block = main[i:i+4]
            self.assertEqual(''.join(row['arm'] for row in block), 'ABBA')
            pair, = set((p['axis'], p['mode'], p['fault']) for p in block)
            order.append(pair)
            settings = [(HistoryTrial(p).history, HistoryTrial(p).budget) for p in block]
            if pair[0] == 'ring':
                self.assertEqual(settings, [(512,'observe'),(1024,'observe'),(1024,'observe'),(512,'observe')])
            else:
                self.assertEqual(settings, [(1024,'observe'),(1024,'limit'),(1024,'limit'),(1024,'observe')])
        self.assertEqual(order, order[::-1])

    def test_wrong_axis(self):
        with self.assertRaises(ValueError):
            HistoryTrial(dict(plan()[1], budget='B'))

    def test_unregistered(self):
        with self.assertRaises(ValueError):
            specification('production')
