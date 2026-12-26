"""Exercise the sealed fixture without loading providers or any network library."""
import asyncio
from hashlib import sha256
import os
import re
import socket
import types
import unittest

from rtc_standby_fixture import _INJECTION, build, clean


SOURCE = b"""from provider import QwenConnection
from seeduplex import SeedConnection
from realtime_models import ModelBinding

class Gateway:
    async def _fetch_xuzhou_weather(self):
        raise AssertionError()

    async def health(self):
        return dict(
            status='ready',
            kiosk=kiosk.ENABLED,
        )
"""


class OfflineTest(unittest.TestCase):
    def fixture(self, **changes):
        env = dict(AVATAR_STANDBY_FIXTURE='fedcba987654', MULTI_AVATAR_RELEASE_ID='fedcba987654',
                   AVATAR_RTC_TRIAL='b3', QWEN_DEMO_PORT='8792')
        env.update(changes)
        # Keep the audit hook in the fake namespace, never add it to the test runner.
        hooks = []
        fake = types.SimpleNamespace
        ns = dict(sys=fake(addaudithook=hooks.append), os=fake(environ=env), re=re,
                  QwenConnection=type('Q', (), {}), SeedConnection=type('S', (), {}),
                  ModelBinding=type('B', (), {}))
        exec(_INJECTION, ns)
        self.assertEqual(len(hooks), 1)
        return ns, hooks[0]

    def test_shape(self):
        digest = sha256(SOURCE).hexdigest()
        guarded = build(SOURCE, digest)
        self.assertIn(b'standby_fixture=dict(_standby_counts)', guarded)
        self.assertIn(b'return dict(ok=False)', guarded)
        for value, expected in ((SOURCE, 'wrong'), (SOURCE + b'#', digest),
                                (guarded, sha256(guarded).hexdigest())):
            with self.assertRaises(ValueError):
                build(value, expected)

    def test_reject_ambiguous(self):
        for value in (SOURCE * 2, SOURCE.replace(b'seeduplex', b'unknown'),
                      SOURCE.replace(b'_fetch_xuzhou_weather', b'other'),
                      SOURCE.replace(b"status='ready'", b"status='idle'")):
            with self.assertRaises(ValueError):
                build(value, sha256(value).hexdigest())

    def test_requires_test_identity(self):
        for changes in (dict(QWEN_DEMO_PORT='6444'), dict(AVATAR_STANDBY_FIXTURE=None),
                        dict(AVATAR_RTC_TRIAL=''), dict(MULTI_AVATAR_RELEASE_ID='a'*12),
                        dict(AVATAR_STANDBY_FIXTURE='z'*12, MULTI_AVATAR_RELEASE_ID='z'*12)):
            with self.assertRaises(RuntimeError):
                self.fixture(**changes)

    def test_no_provider(self):
        scope, _ = self.fixture()
        seen = scope['_standby_counts']
        self.assertTrue(clean(seen))
        for index, method in enumerate((scope['QwenConnection']().open_link, scope['QwenConnection']().connect,
                                        scope['SeedConnection']().connect, scope['ModelBinding']().connect), 1):
            with self.assertRaisesRegex(RuntimeError, 'Model disabled'):
                asyncio.run(method(preflight=True))
            self.assertEqual(seen['model'], index)
            self.assertFalse(clean(seen))

    def test_tcp_and_media(self):
        scope, hook = self.fixture()
        fake = types.SimpleNamespace
        for family, local, other in [(socket.AF_INET, '127.0.0.1', '192.0.2.6'),
                                     (socket.AF_INET6, '::1', '2001:db8::6')]:
            tcp = fake(family=family, type=socket.SOCK_STREAM)
            udp = fake(family=family, type=socket.SOCK_DGRAM)
            hook('socket.connect', (tcp, (local, 10)))
            hook('socket.connect', (udp, (other, 10)))
            hook('open', ())
            with self.assertRaises(PermissionError):
                hook('socket.connect', (tcp, (other, 443)))
        self.assertEqual(scope['_standby_counts'], dict(version=1, model=0, external=2))

    def test_no_coercion(self):
        for value in [None, {}, dict(model=False, version=True, external=0),
                      dict(model=0, version=1, external=0.0), dict(model=0, version=1, external=0, ok=True)]:
            self.assertFalse(clean(value))
