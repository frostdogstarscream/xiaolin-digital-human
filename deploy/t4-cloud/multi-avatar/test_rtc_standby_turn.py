"""Run TURN guard tests without opening any network socket."""
import hashlib
from ipaddress import IPv4Address
import re
import socket
import sys
from types import SimpleNamespace as F
import unittest

from rtc_standby_fixture import build
from rtc_standby_turn import seal, confirm, PINNED
from test_rtc_standby_fixture import SOURCE


def digest(b):
    return hashlib.sha256(b).hexdigest()


BASE = build(SOURCE, digest(SOURCE))
WRAPPED = seal(BASE, digest(BASE))
HOST = str(IPv4Address(0x60000001))


class RelayOnly(unittest.TestCase):
    def fixture(self, **changes):
        env = dict(AVATAR_STANDBY_FIXTURE='feed12345678', MULTI_AVATAR_RELEASE_ID='feed12345678',
                   AVATAR_RTC_TRIAL='b3', QWEN_DEMO_PORT='8792', PEIZONG_LOCAL_TURN='1',
                   XIAOLIN_TURN_PORT='3478', AVATAR_MEDIA_RELAY_PORT='3478',
                   XIAOLIN_TURN_HOST=HOST, AVATAR_MEDIA_RELAY_ONLY=HOST)
        env.update(changes)
        hooks = []
        modules = {}
        fake = F(modules=modules, addaudithook=hooks.append, _getframe=sys._getframe)
        ns = dict(sys=fake, os=F(environ=env), re=re, ModelBinding=F(),
                  SeedConnection=F(), QwenConnection=F())
        guarded = WRAPPED.split(b'from realtime_models import ModelBinding\n')[1].split(b'class Gateway:')[0]
        exec(guarded, ns)

        def endpoint(host=HOST, port=3478):
            hooks[0]("socket.connect", (F(family=socket.AF_INET, type=socket.SOCK_STREAM), (host, port)))

        def ice(*args):
            endpoint(*args)

        modules.update({'aioice.turn': F(create_turn_endpoint=endpoint), 'aioice.ice': F(relayed_candidate=ice)})
        return ice, endpoint, ns

    def test_expected(self):
        ice, _, ns = self.fixture()
        ice()
        self.assertEqual(ns['_trial_media'], dict(turn=1))
        self.assertEqual(ns['_standby_counts'], dict(model=0, external=0, version=1))
        for name in ('QwenConnection', 'SeedConnection', 'ModelBinding'):
            self.assertIs(ns[name].connect, ns['_standby_reject'])

    def test_origin_and_port(self):
        ice, endpoint, ns = self.fixture()
        for fn, args in ((endpoint, ()), (ice, (HOST, 443)), (ice, (str(IPv4Address(0x60000002)),))):
            with self.assertRaises(PermissionError):
                fn(*args)
        self.assertEqual(ns['_trial_media'], dict(turn=0))
        self.assertEqual(ns['_standby_counts']['external'], 3)

    def test_non_default(self):
        ice, endpoint, ns = self.fixture(XIAOLIN_TURN_PORT='5742', AVATAR_MEDIA_RELAY_PORT='5742')
        ice(HOST, 5742)
        self.assertEqual(ns['_trial_media']['turn'], 1)
        with self.assertRaises(PermissionError):
            ice()

    def test_wrong_deployment(self):
        for env in (dict(AVATAR_MEDIA_RELAY_ONLY=''), dict(PEIZONG_LOCAL_TURN='0'),
                    dict(XIAOLIN_TURN_PORT='443', AVATAR_MEDIA_RELAY_PORT='443'),
                    dict(XIAOLIN_TURN_PORT='5742'), dict(AVATAR_MEDIA_RELAY_PORT=''), dict(QWEN_DEMO_PORT='9000'),
                    dict(AVATAR_MEDIA_RELAY_ONLY='localhost', XIAOLIN_TURN_HOST='localhost')):
            with self.assertRaises((RuntimeError, ValueError)):
                self.fixture(**env)

    def test_inputs(self):
        for raw in (SOURCE, WRAPPED, BASE.replace(b'QwenConnection.connect', b'x')):
            with self.assertRaises(ValueError):
                seal(raw, digest(raw))
        with self.assertRaises(ValueError):
            seal(BASE, digest(WRAPPED))

    def test_receipt(self):
        def record(n):
            return dict(relay_pin=True, relay_dials=n)
        for key, fixture in PINNED.items():
            start = dict(fixture=fixture, turn_mode='media-only-v2')
            self.assertEqual(confirm(start, record(0), record(2), key, "old"), dict(turn_tcp_attempts=2))
            for ident, a, b in ((start, 1, 1), (start, 0, True), (start, 0, -1),
                                (dict(fixture=fixture), 0, 1), (dict(fixture='old'), 0, 1),
                                (dict(start, fixture='old'), 0, 2)):
                with self.assertRaises(ValueError):
                    confirm(ident, record(a), record(b), key, 'old')
        self.assertFalse(confirm(dict(fixture='old'), {}, {}, 'G', 'old'))
