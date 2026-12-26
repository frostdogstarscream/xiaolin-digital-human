"""Each opt-in gate for the standby media extension must be satisfied."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import gateway50
from rtc_transport import TransportPolicy


class TestStandbyMediaGrace(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def policy(self, *, studio=True, host="192.0.2.1", **flags):
        opts = dict(TRIAL='b3', SLICE='1', RELAY_RECOVERY='1', PEER_DEADLINE='1', MEDIA_GRACE='1')
        opts.update(flags)
        return TransportPolicy.resolve(bundle_host=host, studio=studio, root=self.root,
            env={'AVATAR_RTC_'+k: v for k, v in opts.items()})

    def test_deactivated_outside_validation_and_on_promotion(self):
        self.assertNotIn('media_grace', self.policy().summary())
        (self.root/'.validating').touch()
        self.assertTrue(self.policy().summary()['media_grace'])
        for values in [dict(studio=False), dict(TRIAL=''), dict(MEDIA_GRACE='')]:
            self.assertNotIn('media_grace', self.policy(**values).summary())
        (self.root/'activated.json').touch()
        self.assertFalse(self.policy().media_grace)

    def test_cannot_replace_missing_transport_dependencies_or_combine_trials(self):
        (self.root/'.validating').touch()
        for flags in [dict(host=None), dict(MEDIA_GRACE='0'),dict(MEDIA_GRACE='2'),
                      dict(SLICE=''), dict(PEER_DEADLINE=''), dict(RELAY_RECOVERY=''),
                      dict(STATS_TIMEOUT='1'), dict(STALL_COOLDOWN='1'), dict(PATH_PROOF='1'),
                      dict(SMALL='1'), dict(STANDBY_RELEASE='1'), dict(BUFFER='1'),
                      dict(PLAYOUT_METER='1'), dict(REPAIR_BUDGET='observe'), dict(OPUS='1')]:
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                self.policy(**flags)

    @patch.object(gateway50, 'cloud_runtime', None)
    async def test_only_loopback_config_adds_the_single_trial_setting(self):
        (self.root/'.validating').touch()
        async def request(remote, **options):
            app=SimpleNamespace(transport=self.policy(**options))
            result=await gateway50.Gateway.rtc_config(app, SimpleNamespace(remote=remote))
            return json.loads(result.text)

        base=await request('127.0.0.1', MEDIA_GRACE='')
        self.assertTrue(base['peerDeadline'])
        self.assertNotIn('mediaGrace',base)
        self.assertEqual(await request('192.0.2.5'),base)
        self.assertEqual(await request('127.0.0.1'),dict(base,mediaGrace=True))
