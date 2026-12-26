"""No GPU, sender, cloud credentials, endpoint or model needed."""
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from rtc_first_interval import START
from rtc_repair_series import register, specification
from rtc_queue_card import CardTap, selected
from rtc_start_queue import InitialRate, LIFETIME, LOCK, PROBES, anchor, plan, provisional_bps
from test_rtc_first_interval import observation


class Sender:
    def __init__(self):
        self.inner = SimpleNamespace(target_bitrate=START)
        self.frames = 59
        self.feedbacks = self.feedback_errors = self.encode_errors = 0
        self._stamp = Mock(side_effect=[1_200_000, 2_450_000])


class QueueTests(TestCase):
    def start(self, arm='B', *, sender=None, raw=None):
        self.sender = sender or Sender()
        self.timer = Mock()
        self.later = Mock(return_value=self.timer)
        self.trial = InitialRate(arm, later=self.later)
        rx, second, tx, last = raw or observation()
        self.trial.sample(rx, tx, self.sender)
        self.assertEqual(self.sender.inner.target_bitrate, START)
        self.trial.sample(second, last, self.sender)
        return self.trial

    def test_sealed_order_and_configuration(self):
        rows = plan()
        root = Path(__file__).resolve().parents[3]
        self.assertEqual((root/'docs'/LOCK).read_text('utf8'), register('startup'))
        self.assertEqual(len(rows), 72)
        self.assertEqual([r['slot'] for r in rows], [f'S{i:03d}' for i in range(72)])
        self.assertEqual([r['arm'] for r in rows[len(PROBES):]], list('ABBA')*16)
        self.assertEqual({(anchor(r)['history'], anchor(r)['budget']) for r in rows}, {('1024', 'A')})
        self.assertFalse('rtc_start_queue.py' in specification('history')[1])
        for change in (dict(budget='B'), dict(history='512'), dict(axis='ring')):
            with self.assertRaises(ValueError):
                anchor(dict(rows[-1], **change))

    def test_clamp_and_type(self):
        self.assertEqual([provisional_bps(v) for v in (4800000, 5600000, 6300000)],
                         [5000000, 5260000, 5800000])
        for bad in (-1, 7000000, True, 5500000., '5000000'):
            with self.assertRaises(ValueError):
                provisional_bps(bad)

    def test_timer_restores_only_once(self):
        t = self.start()
        self.later.assert_called_once_with(LIFETIME, t.release)
        self.assertEqual(self.sender.feedbacks, 0)
        self.assertEqual(self.sender.inner.target_bitrate, 5260000)
        self.assertIsNone(t.first)
        t.sample(None, None, None)
        t.release()
        self.timer.cancel.assert_called_once()
        self.assertEqual(self.sender.inner.target_bitrate, START)
        self.assertEqual(t.record['release'], 'expired')
        self.sender.inner.target_bitrate = 2100000
        t.release()
        self.assertEqual(self.sender.inner.target_bitrate, 2100000)
        self.assertEqual(self.sender._stamp.call_count, 2)

    def test_native_update_even_same_value_always_wins(self):
        for bps in (5260000, 4100000, START):
            t = self.start()
            self.sender.feedbacks = 1
            self.sender.inner.target_bitrate = bps
            t.release()
            self.assertEqual(t.record['release'], 'native')
            self.assertEqual(self.sender.inner.target_bitrate, bps)

    def test_unknown_owner_or_change_not_overwritten(self):
        t = self.start()
        self.sender.inner = SimpleNamespace(target_bitrate=5260000)
        t.release()
        self.assertEqual(t.record['release'], 'replaced')
        self.assertEqual(self.sender.inner.target_bitrate, 5260000)
        t = self.start()
        self.sender.inner.target_bitrate = 5000000
        t.release()
        self.assertEqual(t.record['release'], 'changed')
        self.assertEqual(self.sender.inner.target_bitrate, 5000000)

    def test_no_counterfeit_feedback_or_delayed_action(self):
        self.assertEqual(self.start('A').record['action'], 'observe')
        self.later.assert_not_called()
        for field in ('feedbacks', 'feedback_errors', 'encode_errors'):
            sender = Sender()
            setattr(sender, field, 1)
            self.assertEqual(self.start(sender=sender).record['action'], 'superseded')
            self.later.assert_not_called()
        raw = observation()
        raw[1]['state'] = 'failed'
        t = self.start(raw=raw)
        rx, second, tx, last = observation()
        t.sample(rx, tx, self.sender)
        t.sample(second, last, self.sender)
        self.later.assert_not_called()
        self.assertEqual(t.record['decision']['reason'], 'route')

    def test_early_abort_and_replaced_sender(self):
        rx, second, tx, last = observation()
        t = InitialRate('B', later=Mock(side_effect=RuntimeError('closing')))
        sender = Sender()
        t.sample(rx, tx, sender)
        with self.assertRaises(RuntimeError):
            t.sample(second, last, sender)
        self.assertEqual(sender.inner.target_bitrate, START)
        t = InitialRate('B')
        t.sample(rx, tx, sender)
        with self.assertRaises(ValueError):
            t.sample(second, last, Sender())
        self.assertIsNone(t.first)


class CaptureTests(TestCase):
    class Inner:
        codec = SimpleNamespace(bit_rate=START)

        @staticmethod
        def _split_bitstream(data):
            return [data[4:]]

        def _encode_frame(self, frame, force_keyframe):
            yield from self._split_bitstream(b'\0\0\0\1abcd')

    def test_capture_and_restore(self):
        encoder = self.Inner()
        tap = CardTap(encoder)
        frame = SimpleNamespace(pts=0, time_base=Fraction(1, 90000))
        self.assertEqual(list(encoder._encode_frame(frame, False)), [b'abcd'])
        self.assertEqual(tap.rows, [(b'\0\0\0\1abcd', START)])
        self.assertFalse(tap.error)
        with self.assertRaises(ValueError):
            CardTap(encoder)
        tap.detach()
        tap.detach()
        self.assertEqual(vars(encoder), {})
        with self.assertRaises(ValueError):
            tap.analyze(None)

    def test_reject_shifted_input(self):
        encoder = self.Inner()
        tap = CardTap(encoder)
        list(encoder._encode_frame(SimpleNamespace(pts=1800, time_base=Fraction(1, 90000)), False))
        self.assertTrue(tap.error)
        tap.detach()
        self.assertEqual(sum(selected(i) for i in range(1000)), 360)
