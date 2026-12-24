"""Offline checks for the role boundary. No credentials or live services."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

import capabilities as cap
from provider import voice_for, SEED_MODEL, MODEL
from role_profiles import AVATAR_PROFILES, _registry


class IsolationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.settings = cap.Settings(self.path)
        self.router = cap.Router(self.settings, None)
        self.turn = dict(id='same', user='same', avatar_id='xiaolin',
                         revision=self.settings.value['revision'], cancelled=False)

    def test_unknown_identity_does_not_select_a_voice_or_profile(self):
        for aid in ('missing', '', None, 'XIAOLIN'):
            for lookup in (cap.avatar_profile, voice_for, lambda a: voice_for(a, SEED_MODEL)):
                with self.subTest(aid=aid, lookup=lookup), self.assertRaises(ValueError):
                    lookup(aid)
        with self.assertRaises(ValueError):
            voice_for('peizong', 'different-model')

    def test_invalid_on_disk_identity_is_not_repaired_as_another_avatar(self):
        for aid in ('missing', '', None):
            data = json.dumps(dict(avatar_id=aid))
            self.settings.path.write_text(data, encoding='utf-8')
            with self.assertRaises(ValueError):
                cap.Settings(self.path)
            self.assertEqual(self.settings.path.read_text('utf-8'), data)
        with patch.object(cap, 'AVATARS', ('peizong',)):
            with self.assertRaises(ValueError):
                cap.Settings(self.path / 'absent')
            self.assertFalse((self.path / 'absent/settings.json').exists())

    def test_same_user_same_turn_distinct_stores(self):
        for aid in ('xiaolin', 'peizong'):
            st = self.router.store_for(aid)
            for kind in ('knowledge', 'memory'):
                st.put(kind, 'same', 'test', aid, 'model', [1], 'same')
            self.assertIsNone(st.claim('same', 'tool'))
        for aid in ('xiaolin', 'peizong'):
            for kind in ('knowledge', 'memory'):
                self.assertEqual([r['content'] for r in self.router.store_for(aid).rows(kind, 'same')], [aid])
        for aid in ('missing', ''):
            with self.assertRaises(ValueError):
                self.router.store_for(aid)

    async def test_mismatched_role_is_rejected_before_retrieval(self):
        self.router._legacy_search = AsyncMock(return_value={'status':'unexpected'})
        for turn, requested in ((self.turn, 'peizong'), (dict(self.turn, avatar_id='peizong'), None),
                                (dict(self.turn, avatar_id=''), None), (self.turn, '')):
            result = await self.router.search('knowledge', 'q', 'same', turn, requested)
            self.assertEqual(result['status'], 'disabled')
        self.router._legacy_search.assert_not_awaited()

    async def test_late_answer_cannot_follow_role_change(self):
        async def delayed(*args):
            self.settings.update({'avatar_id':'peizong'})
            return {'status':'ok','matches':['old answer']}
        self.router._legacy_search = delayed
        result = await self.router.search('knowledge','q','same',self.turn)
        self.assertEqual(result['matches'], [])

    def test_current_turn_requires_same_identity_even_at_same_revision(self):
        self.assertTrue(self.router.current(self.turn))
        self.assertFalse(self.router.current(dict(self.turn, avatar_id='peizong')))
        self.assertFalse(self.router.current(dict(self.turn, avatar_id=None)))

    def test_catalog_is_a_copy_and_known_voices_do_not_change(self):
        expected = {'xiaolin': ('longanqian_v3.1', 'zh_female_vv_jupiter_bigtts'),
                    'peizong': ('qwen-audio-3.1-realtime-flash-samplevoice-00000000000000000000000000000002',
                                'zh_female_zhixingnv_uranus_bigtts')}
        for aid, pair in expected.items():
            self.assertEqual((voice_for(aid, MODEL),voice_for(aid, SEED_MODEL)),pair)
        catalog = cap.public_avatar_catalog()
        catalog[0]['gestures'].clear()
        self.assertTrue(cap.public_avatar_catalog()[0]['gestures'])

    def test_immutable_bindings_and_no_aliases(self):
        x = AVATAR_PROFILES['xiaolin']
        with self.assertRaises(TypeError):
            x['voices'][MODEL] = 'other'
        for change in ({'knowledge_db':x['knowledge_db'].upper()},
                       {'knowledge_db':'../other.sqlite3'}, {'voices':x['voices']}):
            altered = dict(AVATAR_PROFILES['peizong'], **change)
            with self.assertRaises(ValueError):
                _registry({'xiaolin':x, 'peizong':altered})

    def test_ambiguous_settings_in_kiosk_never_assume_xiaolin(self):
        raw = {key:cap.DEFAULT[key] for key in ('revision','dialogue_mode','lipsync_backend',
               'model','coordinator_enabled','mcp_enabled','knowledge_enabled',
               'memory_enabled','gestures_enabled')}
        self.settings.path.write_text(json.dumps(raw),'utf8')
        with patch.dict('os.environ', XIAOLIN_KIOSK='1'), self.assertRaises(ValueError):
            cap.Settings(self.path)
        self.assertEqual(json.loads(self.settings.path.read_text('utf8')),raw)

    async def test_no_foreign_poster_welcome_or_persona(self):
        from gateway50 import Gateway
        gateway = SimpleNamespace(settings=self.settings, posters={'xiaolin':b'old'}, poster_jpeg=b'old')
        res = await Gateway.poster_api(gateway, SimpleNamespace(query={'avatar':'peizong'}))
        self.assertEqual(res.status,204)
        for func in (Gateway.active_persona, Gateway.active_persona_prompt):
            with self.assertRaises(ValueError):
                func(gateway,'unknown')
        with self.assertRaises(ValueError):
            await Gateway.get_welcome_pcm(gateway,'hello','unknown')

    async def test_ready_message_transmits_only_the_legacy_fay_profile(self):
        from gateway50 import Gateway, Session
        gateway = Gateway.__new__(Gateway)
        gateway.settings = self.settings
        gateway.persona = gateway.peizong_persona = {}
        gateway.mcp_catalog = []
        gateway.fay_core_running = False
        for aid in ('peizong', 'xiaolin'):
            self.settings.update({'avatar_id':aid})
            ws = SimpleNamespace(closed=False, send_json=AsyncMock())
            await Session.emit(SimpleNamespace(closed=False,ws=ws), 'ready',
                               avatars=cap.public_avatar_catalog(), fay=gateway.fay_summary())
            message = json.loads(json.dumps(ws.send_json.await_args.args[0]))
            profile = message['fay']['avatar_profile']
            self.assertEqual(profile['id'], aid)
            self.assertEqual(profile['gestures'],list(AVATAR_PROFILES[aid]['gestures']))
            self.assertFalse({'persona','knowledge_rule','voices','seed_label'} & profile.keys())
