"""Deterministic expiry, ownership and rollback tests. No clock sleeps."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from rtc_deadline_trial import Deadline, report
from rtc_first_interval import START
from rtc_start_queue import InitialRate
from test_rtc_first_interval import observation


class DeadlineCases(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.queue = []
        self.done = Mock()

    def arm(self, delay=1.25, cb=None):
        def later(seconds, fn):
            event = Mock()
            self.queue.append((seconds, fn, event))
            return event
        return Deadline(delay, cb or self.done, schedule=later, clock=lambda: self.now, resolution=.015625)

    def test_early_observations(self):
        for t in (1_225_770, 1_229_959):
            with self.subTest(t=t):
                self.setUp()
                timer = self.arm()
                self.now = t * 1000
                self.queue[0][1]()
                self.assertFalse(self.done.called)
                self.assertEqual(timer.initial_margin_us, t-1_250_000)
                self.assertAlmostEqual(self.queue[1][0], 1.25-t/1e6+.015625)
                self.now = 1_251_200_000
                self.queue[0][1]()  # stale delivery
                self.assertFalse(self.done.called)
                self.queue[1][1]()
                self.queue[1][1]()
                self.done.assert_called_once()
                self.assertIsNone(timer.error)

    def test_no_extra_delay(self):
        timer = self.arm()
        self.now = 1_250_000_000
        self.queue[0][1]()
        self.done.assert_called_once()
        self.assertEqual(timer.attempts, 0)

    def test_cancel_during_correction(self):
        timer = self.arm()
        self.queue[0][1]()
        timer.cancel()
        self.queue[1][2].cancel.assert_called_once()
        self.now = 1_800_000_000
        self.queue[1][1]()
        self.assertFalse(self.done.called)

    def test_cleanup_on_stuck_clock(self):
        timer = self.arm()
        for i in range(4):
            self.queue[i][1]()
        self.assertEqual(timer.attempts, 3)
        self.assertEqual(timer.error, 'early')
        self.done.assert_called_once()

    def test_cleanup_on_reschedule_error(self):
        timer = self.arm()
        timer.schedule = Mock(side_effect=RuntimeError)
        self.queue[0][1]()
        self.assertEqual(timer.error, 'schedule')
        self.done.assert_called_once()

    def test_native_feedback_wins_even_during_correction(self):
        for action in ['same', 'different', 'abort', 'normal']:
            self.setUp()
            source = SimpleNamespace(inner=SimpleNamespace(target_bitrate=START), _stamp=lambda: self.now//1000,
                                     frames=55, feedbacks=0, feedback_errors=0, encode_errors=0)
            trial = InitialRate('B', later=self.arm)
            rx, after, tx, sent = observation()
            trial.sample(rx, tx, source)
            trial.sample(after, sent, source)
            self.now = 1_225_770_000
            self.queue[0][1]()
            self.assertNotEqual(source.inner.target_bitrate, START)
            if action in ('same', 'different'):
                source.feedbacks += 1
                if action == 'different':
                    source.inner.target_bitrate = 4_900_000
            if action == 'abort':
                trial.release()
            desired = source.inner.target_bitrate if source.feedbacks else START
            self.now = 1_251_400_000
            self.queue[1][1]()
            self.assertEqual(source.inner.target_bitrate, desired)
            self.assertEqual(trial.record['release'], 'native' if source.feedbacks else 'expired')
            self.assertEqual(trial.record['release_us'], 1_225_770 if action == 'abort' else 1_251_400)

    def test_incomplete_and_duplicate_observations(self):
        a = dict(index=0, arm='A', initial_margin_us=-26_000, elapsed_us=1_224_000,
                 loop_us=1_230_000, checks=0, error=None)
        b = dict(a, arm='B', checks=1, elapsed_us=1_251_000)
        self.assertEqual(report([b, a], 1)['A']['outside'], 1)
        self.assertEqual(report([b, a], 1)['B']['early'], 0)
        for records in ([a], [b, b], [a, dict(b, checks=False)], [a, dict(b, index=1)]):
            with self.assertRaises(ValueError):
                report(records, 1)
