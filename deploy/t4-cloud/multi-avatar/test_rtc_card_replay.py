"""Replay is bound to one owner, one fixed phrase, and a unique test instance."""
import hashlib
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

import rtc_card_replay as card


class Replay(unittest.TestCase):
    def setUp(self):
        self.reference = Mock()
        self.reference.is_symlink.return_value = False
        self.reference.is_file.return_value = True
        self.reference.stat.return_value.st_size = 98344
        self.raw = bytes(98344)
        self.reference.read_bytes.return_value = self.raw
        key = '0'*12
        self.ns = dict(hashlib=hashlib, Path=lambda path: self.reference, time=time,
                       os=NS(environ=dict(AVATAR_STANDBY_FIXTURE=key)),
                       _standby_counts=dict(model=0, external=0))
        exec(card.BODY.replace('EXPECTED_HASH', hashlib.sha256(self.raw).hexdigest())
             .replace('REPEATS', str(card.CYCLES)), self.ns)
        self.request = dict(type='rtc_calibration', key=key)
        self.s = NS(closed=False, wake_listening=True, awake=False, provider=False, fay_active=False,
                    pc=NS(connectionState='connected'), jobs={}, _enqueue_filler_pcm=Mock(),
                    p=NS(generation=16, asr=NS(queue=NS(empty=Mock(return_value=True)))))
        self.g = NS(owner=self.s)
        self.dispatch = self.ns['_send_card']

    def test_exactly_once(self):
        self.dispatch(self.g, self.s, self.request)
        self.s._enqueue_filler_pcm.assert_called_once_with(self.raw * 6)
        note = self.ns['_trial_card']
        self.assertEqual((note['generation'], note['samples'], note['sent']), (16, 295032, 1))
        with self.assertRaises(RuntimeError):
            self.dispatch(self.g, self.s, self.request)
        self.assertEqual(note['blocked'], 1)
        self.assertEqual(self.s._enqueue_filler_pcm.call_count, 1)

    def test_session_and_message_scope(self):
        for field, value in [('closed', True), ('wake_listening', False), ('awake', True),
                             ('provider', True), ('fay_active', True), ('jobs', {'x': 2}), ('pc', None),
                             ('pc', NS(connectionState='connecting')), ('p', None)]:
            self.setUp()
            setattr(self.s, field, value)
            with self.assertRaises(RuntimeError):
                self.dispatch(self.g, self.s, self.request)
            self.s._enqueue_filler_pcm.assert_not_called()
        for change in (dict(key='1'*12), dict(data=''), dict(type='wake'), dict(url='local')):
            self.setUp()
            with self.assertRaises(RuntimeError):
                self.dispatch(self.g, self.s, {**self.request, **change})
            self.s._enqueue_filler_pcm.assert_not_called()

    def test_other_owner_and_queue(self):
        for change in ('owner', 'queue', 'model', 'external'):
            self.setUp()
            if change == 'owner':
                self.g.owner = NS()
            elif change == 'queue':
                self.s.p.asr.queue.empty.return_value = False
            else:
                self.ns['_standby_counts'][change] = 1
            with self.assertRaises(RuntimeError):
                self.dispatch(self.g, self.s, self.request)
            self.s._enqueue_filler_pcm.assert_not_called()

    def test_bad_input(self):
        self.reference.read_bytes.return_value = b'x' * 98344
        with self.assertRaises(RuntimeError):
            self.dispatch(self.g, self.s, self.request)
        self.reference.is_symlink.return_value = True
        with self.assertRaises(RuntimeError):
            self.dispatch(self.g, self.s, self.request)
        self.s._enqueue_filler_pcm.assert_not_called()

    def test_only_pinned_gateway_sources(self):
        for data in [b'', b'# unexpected', None]:
            with self.assertRaises(ValueError):
                card.build(data)
        with self.assertRaises(ValueError):
            card.once('aa', 'a', 'b')
