from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

from provider import QwenConnection
from realtime_models import ADAPTERS, ModelBinding, SessionMismatch
from role_profiles import MODEL, MODELS, SEED_MODEL, voice_for
from seeduplex import SeedConnection


def options():
    return dict(instructions='session-specific', tools=[], coordinated=False,
                vad_threshold=.65, vad_silence_ms=600)


class ModelBindingTests(IsolatedAsyncioTestCase):
    def test_explicit_routes_and_no_cross_role_voice(self):
        self.assertEqual(set(ADAPTERS), set(MODELS))
        for model in MODELS:
            bindings = [ModelBinding(role, model) for role in ('peizong', 'xiaolin')]
            self.assertNotEqual(bindings[0].voice, bindings[1].voice)
            for binding in bindings:
                conn = binding.create(**options())
                other = binding.create(**options())
                self.assertIsNot(conn, other)
                if model == SEED_MODEL:
                    self.assertIsInstance(conn, SeedConnection)
                    actual = conn.config['audio']['output']['voice']
                else:
                    self.assertIsInstance(conn, QwenConnection)
                    self.assertEqual(conn.model, model)
                    actual = conn.voice
                self.assertEqual(actual, voice_for(binding.avatar_id, model))
        for role, model in [('unknown', MODEL), ('peizong', 'not-configured'), ('xiaolin', None)]:
            with self.assertRaises(ValueError):
                ModelBinding(role, model)

    def test_native_capabilities_are_not_shared(self):
        seed = ModelBinding('peizong', SEED_MODEL)
        qwen = ModelBinding('peizong', MODEL)
        self.assertFalse(seed.supports_direct_tools)
        self.assertTrue(qwen.supports_direct_tools)
        semantic = Mock()
        conn = seed.create(**options(), duplex=True, semantics=semantic)
        self.assertTrue(conn.duplex)
        self.assertEqual(conn.endpoint_mode, 'seed_semantic')
        self.assertEqual(seed.create(**options()).endpoint_mode, 'seed_native')
        live = qwen.create(**options(), turn_mode='smart_turn', disable_thinking=True)
        self.assertEqual(live.turn_detection_spec()['type'], 'smart_turn')
        self.assertTrue(live.test_disable_thinking)
        self.assertEqual(qwen.create(**options()).turn_detection_spec()['type'], 'server_vad')

    async def test_fail_closed_before_receiving_audio(self):
        selected = ModelBinding('peizong', MODEL)
        for reply in (dict(voice=voice_for('xiaolin', MODEL)), dict(model=SEED_MODEL), None):
            conn = SimpleNamespace(connect=AsyncMock(return_value=reply), close=AsyncMock())
            with self.assertRaises(SessionMismatch):
                await selected.connect(conn)
            conn.close.assert_awaited_once()
            conn.connect.assert_awaited_once()
        conn = SimpleNamespace(connect=AsyncMock(return_value={}), close=AsyncMock())
        with self.assertRaises(SessionMismatch):
            await selected.connect(conn, preflight=True)

    async def test_handshake_retry_only_for_borrowed_link(self):
        binding = ModelBinding('peizong', MODEL)
        expected = dict(model=MODEL, voice=binding.voice)
        for borrowed in (True, False):
            conn = SimpleNamespace(preconnected=borrowed, connect=AsyncMock(side_effect=[OSError(), expected]))
            if borrowed:
                self.assertEqual(await binding.connect(conn), expected)
                self.assertEqual(conn.connect.await_count, 2)
            else:
                with self.assertRaises(OSError):
                    await binding.connect(conn)
                conn.connect.assert_awaited_once()
