"""The one-minute watch-level hold is only for loopback validation."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import gateway50
from rtc_transport import TransportPolicy


class TrialConfig(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def policy(self, *, host="192.0.2.1", studio=True, **values):
        flags = dict(TRIAL='b3', SLICE='1', RELAY_RECOVERY='1', STALL_COOLDOWN='1')
        flags.update(values)
        return TransportPolicy.resolve(bundle_host=host, studio=studio, root=self.root,
            env={'AVATAR_RTC_' + k: v for k, v in flags.items()})

    def test_never_active_by_default(self):
        self.assertNotIn('stall_cooldown', self.policy().summary())
        (self.root / '.validating').touch()
        self.assertTrue(self.policy().summary()['stall_cooldown'])
        self.assertFalse(self.policy(studio=False).stall_cooldown)
        self.assertFalse(self.policy(TRIAL='stable').stall_cooldown)
        self.assertFalse(self.policy(STALL_COOLDOWN='').stall_cooldown)
        (self.root / 'activated.json').touch()
        self.assertFalse(self.policy().stall_cooldown)

    def test_one_factor(self):
        (self.root / '.validating').touch()
        for flags in (dict(host=None), dict(SLICE=''), dict(RELAY_RECOVERY=''),
                      dict(PEER_DEADLINE='1'), dict(STANDBY_RELEASE='1'), dict(STATS_TIMEOUT='1'),
                      dict(STALL_COOLDOWN='0'), dict(PATH_PROOF='1'), dict(BUFFER='fixed'),
                      dict(TX_TRACE='1'), dict(INITIAL_ROUTE='early'), dict(REPAIR_BUDGET='limit')):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                self.policy(**flags)

    @patch.object(gateway50, 'cloud_runtime', None)
    async def test_only_isolated_origin_may_enable_the_client_guard(self):
        (self.root / '.validating').touch()

        async def flags(remote, **kwargs):
            gateway = SimpleNamespace(transport=self.policy(**kwargs))
            response = await gateway50.Gateway.rtc_config(gateway, SimpleNamespace(remote=remote))
            return json.loads(response.text)

        normal = await flags('127.0.0.1', STALL_COOLDOWN='')
        self.assertNotIn('stallCooldown', normal)
        self.assertEqual(await flags('192.0.2.2'), normal)
        self.assertEqual(await flags('127.0.0.1'), dict(normal, stallCooldown=True))
