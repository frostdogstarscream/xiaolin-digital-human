import asyncio
import json
import struct
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from capabilities import Settings, instruction
from dialogue_logger import DialogueLogger, redact_secrets
from human_turn_helpers import (
    build_interrupted_hint,
    has_leaked_tool_tag,
    is_continue_request,
    is_farewell_utterance,
    is_noise_fragment,
    parse_stop_command,
    split_interrupted_text,
    strip_control_tags,
)
from provider import ProviderError, QwenConnection
from wake_gate import WakeBuffer, WELCOME_RESPONSES, rms_from_db, db_from_rms


class FakeWs:
    def __init__(self, incoming=None):
        self.incoming = list(incoming or [])
        self.sent = []

    async def send(self, payload):
        self.sent.append(json.loads(payload))

    async def recv(self):
        return self.incoming.pop(0)


class SettingsAndVadTests(unittest.TestCase):
    def test_legacy_settings_migration_and_partial_updates(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            legacy = {
                'revision': 5,
                'dialogue_mode': 'qwen_realtime',
                'lipsync_backend': 'wav2lip',
                'model': 'qwen-audio-3.1-realtime-flash',
                'coordinator_enabled': True,
                'mcp_enabled': True,
                'knowledge_enabled': True,
                'memory_enabled': True,
                'gestures_enabled': True,
            }
            (state_dir / 'settings.json').write_text(json.dumps(legacy), encoding='utf-8')
            s = Settings(state_dir)
            pub = s.public()
            self.assertEqual(pub['vad_silence_ms'], 900)
            self.assertEqual(pub['vad_threshold'], 0.65)
            self.assertIs(pub['barge_in_enabled'], False)
            self.assertEqual(pub['wake_silence_ms'], 900)
            self.assertEqual(pub['idle_timeout_seconds'], 30)
            self.assertEqual(pub['listen_db_threshold'], -40)
            self.assertEqual(pub['barge_in_db_threshold'], -24)
            self.assertIs(pub['mic_agc_enabled'], False)

            # Voice-only partial update preserves model/capability settings
            updated = s.update({'vad_silence_ms': 1300, 'barge_in_enabled': True, 'idle_timeout_seconds': 0, 'listen_db_threshold': -35, 'barge_in_db_threshold': -20, 'mic_agc_enabled': True, 'wake_word': '小智小智, 数字管家'})
            self.assertEqual(updated['vad_silence_ms'], 1300)
            self.assertIs(updated['barge_in_enabled'], True)
            self.assertEqual(updated['idle_timeout_seconds'], 0)
            self.assertEqual(updated['listen_db_threshold'], -35)
            self.assertEqual(updated['barge_in_db_threshold'], -20)
            self.assertIs(updated['mic_agc_enabled'], True)
            self.assertEqual(updated['wake_word'], '小智小智，数字管家')
            self.assertEqual(updated['model'], 'qwen-audio-3.1-realtime-flash')
            self.assertIs(updated['mcp_enabled'], True)

            # Model-only partial update preserves voice breakpoint settings
            updated2 = s.update({'dialogue_mode': 'fay_agent', 'memory_enabled': False})
            self.assertEqual(updated2['dialogue_mode'], 'fay_agent')
            self.assertIs(updated2['memory_enabled'], False)
            self.assertEqual(updated2['vad_silence_ms'], 1300)
            self.assertIs(updated2['barge_in_enabled'], True)
            self.assertEqual(updated2['barge_in_db_threshold'], -20)

    def test_settings_validation_rejects_booleans_and_out_of_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Settings(Path(tmp))
            with self.assertRaises(ValueError):
                s.update({'vad_silence_ms': True})
            with self.assertRaises(ValueError):
                s.update({'vad_silence_ms': 350})
            with self.assertRaises(ValueError):
                s.update({'vad_silence_ms': 2600})
            with self.assertRaises(ValueError):
                s.update({'vad_threshold': 0.2})
            with self.assertRaises(ValueError):
                s.update({'vad_threshold': False})
            with self.assertRaises(ValueError):
                s.update({'wake_silence_ms': 250})
            with self.assertRaises(ValueError):
                s.update({'idle_timeout_seconds': 5})
            with self.assertRaises(ValueError):
                s.update({'barge_in_enabled': 'true'})
            with self.assertRaises(ValueError):
                s.update({'listen_db_threshold': True})
            with self.assertRaises(ValueError):
                s.update({'listen_db_threshold': -70})
            with self.assertRaises(ValueError):
                s.update({'barge_in_db_threshold': -5})
            with self.assertRaises(ValueError):
                s.update({'mic_agc_enabled': 'false'})
            with self.assertRaises(ValueError):
                s.update({'wake_word': '停止回复'})
            with self.assertRaises(ValueError):
                s.update({'unknown_key': 123})

    def test_has_greeted_instruction_and_db_math(self):
        s = Settings(Path(tempfile.mkdtemp()))
        first_inst = instruction(s.public(), None, persona_prompt='我是小霖', has_greeted=False)
        env_inst = instruction(
            s.public(),
            None,
            persona_prompt='我是小霖',
            has_greeted=False,
            env_context='当前日期：2026年11月24日 星期二；本地（徐州）实时天气：晴，气温10°C。',
        )
        next_inst = instruction(s.public(), None, persona_prompt='我是小霖', has_greeted=True)
        self.assertIn('自然口语', first_inst)
        self.assertIn('当前日期：', first_inst)
        self.assertNotIn('epoch', first_inst)
        self.assertIn('气温10°C', env_inst)
        self.assertNotIn('禁止再次说“你好”', first_inst)
        self.assertIn('禁止再次说“你好”', next_inst)
        self.assertAlmostEqual(db_from_rms(rms_from_db(-24)), -24.0, delta=0.2)
        self.assertEqual(db_from_rms(0), -100.0)

    def test_wake_buffer_900ms_pause_preservation(self):
        wb = WakeBuffer(silence_ms=900, vad_threshold=0.65)
        silence = b'\x00\x00' * 1600  # 100ms
        speech = struct.pack('<' + 'h' * 1600, *([1500, -1500] * 800))
        self.assertIsNone(wb.feed(speech))
        self.assertIsNone(wb.feed(speech))
        # 0.7s pause between "小霖小霖" and the follow-up question must NOT cut
        for _ in range(7):
            self.assertIsNone(wb.feed(silence))
        self.assertIsNone(wb.feed(speech))
        # Now 0.9s silence after speech completes triggers finalization
        out = None
        for _ in range(9):
            res = wb.feed(silence)
            if res is not None:
                out = res
        self.assertIsNotNone(out)

        wb.configure(silence_ms=600, vad_threshold=0.78)
        self.assertAlmostEqual(wb.silence_limit, 0.6)
        self.assertGreater(wb.rms_limit, 0.012)

    def test_human_turn_helpers(self):
        self.assertEqual(strip_control_tags('[gesture:welcome-wave]<think>internal</think>你好，请问[emotion:smile]'), '你好，请问')
        self.assertEqual(strip_control_tags('[Tool: coordinate_turn]'), '')
        self.assertEqual(strip_control_tags('<tool_call>{"name":"coordinate_turn"}</tool_call>答'), '答')
        self.assertTrue(has_leaked_tool_tag('[Tool: coordinate_turn]'))
        self.assertTrue(has_leaked_tool_tag('<tool_call>x</tool_call>'))
        self.assertFalse(has_leaked_tool_tag('你好，请问有什么可以帮您？'))
        self.assertEqual(parse_stop_command('停止回复'), ('stop_only', ''))
        self.assertEqual(parse_stop_command('小霖小霖，打断一下。'), ('stop_only', ''))
        self.assertEqual(parse_stop_command('停'), ('stop_only', ''))
        self.assertEqual(parse_stop_command('打断一下，讲讲政务项目'), ('stop_and_ask', '讲讲政务项目'))
        self.assertEqual(parse_stop_command('小智小智，停止回复', '小智小智'), ('stop_only', ''))
        self.assertEqual(parse_stop_command('数字管家，打断一下，讲讲新方案', '小智小智，数字管家'), ('stop_and_ask', '讲讲新方案'))
        self.assertIsNone(parse_stop_command('停车位在哪里'))
        self.assertIsNone(parse_stop_command('刚才打断你了吗'))

        self.assertTrue(is_continue_request('继续讲刚才的'))
        self.assertTrue(is_farewell_utterance('好的谢谢，再见！'))
        self.assertFalse(is_farewell_utterance('再见两个字怎么写'))
        self.assertTrue(is_noise_fragment('就像'))
        self.assertFalse(is_noise_fragment('你好'))
        self.assertFalse(is_noise_fragment('继续'))

        spoken, unspoken = split_interrupted_text('第一句话讲完了。第二句话还在后面慢慢说。', 2200, 6000)
        self.assertIn('第一句话', spoken)
        self.assertIn('第二句话', unspoken)
        hint = build_interrupted_hint({'spoken': spoken, 'unspoken': unspoken, 'played_ms': 2200, 'at': time.monotonic()})
        self.assertIn('尚未说出的后半段', hint)


class DialogueLoggerTests(unittest.TestCase):
    def test_first_terminal_reason_survives_late_cleanup_in_both_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            log=DialogueLogger(root)
            endings=('provider_cancelled','empty_response','superseded','idle_sleep','stopped','disconnected')
            for name in endings:
                log.start_turn(name,session_id='local',mode='qwen_realtime',model='test',source='voice')
                log.update_turn(name,status=name,detail={'reason':name})
                log.update_turn(name,status='interrupted_manual',detail={'reason':'late'})
                log.update_turn(name,user_text='迟到的转写')
            rows=log.query('turn',50)['entries']
            self.assertEqual({r['status'] for r in rows},set(endings))
            self.assertTrue(all(r['detail']['reason']==r['status'] for r in rows))
            self.assertFalse(log.query('interrupted',50)['entries'])
            disk=[json.loads(line) for file in (root/'logs').glob('dialogue-*.jsonl')
                  for line in file.read_text(encoding='utf8').splitlines() if line.strip()]
            self.assertCountEqual([r['status'] for r in disk],endings)

    def test_redact_secrets(self):
        raw = {
            'msg': 'Failed with key sk-abcdef1234567890xyz and Bearer my.secret.token here',
            'nested': ['custom-secret-value'],
        }
        cleaned = redact_secrets(raw, extra_secrets=('custom-secret-value',))
        self.assertNotIn('sk-abcdef1234567890xyz', cleaned['msg'])
        self.assertNotIn('my.secret.token', cleaned['msg'])
        self.assertIn('[redacted]', cleaned['msg'])
        self.assertEqual(cleaned['nested'], ['[redacted]'])

    def test_turn_lifecycle_error_filtering_export_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            dlog = DialogueLogger(Path(tmp))
            dlog.start_turn('t1', session_id='s1', mode='qwen_realtime', model='qwen-audio-3.1-realtime-flash', source='voice', user_text='你好')
            dlog.update_turn('t1', assistant_text='您好，请问有什么可以帮您？', status='completed', detail={'input_to_pcm_ms': 240.5, 'audio_seconds': 2.1})
            # Calling update_turn again with non-failed terminal status must not alter completed or emit duplicate JSONL
            dlog.update_turn('t1', status='interrupted_manual')

            dlog.start_turn('t2', session_id='s1', mode='fay_agent', model='fay-agent', source='voice', user_text='长问题')
            dlog.update_turn('t2', status='interrupted_voice', detail={'interrupted_reason': '语音插话打断'})

            dlog.start_turn('t3', session_id='s1', mode='qwen_realtime', model='qwen-audio-3.1-realtime-flash', source='text', user_text='触发错误')
            try:
                raise RuntimeError('Token sk-secretkey9988776655 failed')
            except RuntimeError as exc:
                dlog.log_event('provider_response', '模型回复失败：rate_limit', level='error', error_code='rate_limit', session_id='s1', turn_id='t3', mode='qwen_realtime', model='qwen-audio-3.1-realtime-flash', exc=exc, status_details={'reason': 'rate_limit'})

            # Subsequent sleep/stop cleanup must NOT overwrite terminal failed status
            dlog.update_turn('t3', status='interrupted_manual')

            all_res = dlog.query('all', 50)
            self.assertEqual(all_res['counts']['total'], 4)
            self.assertEqual(all_res['counts']['turns'], 3)
            self.assertEqual(all_res['counts']['errors'], 2)  # evt + failed t3 turn
            self.assertEqual(all_res['counts']['interrupted'], 1)

            err_res = dlog.query('error', 50)
            self.assertEqual(len(err_res['entries']), 2)
            t3_entry = [e for e in err_res['entries'] if e['id'] == 'turn_t3'][0]
            self.assertEqual(t3_entry['status'], 'failed')
            self.assertEqual(t3_entry['error_code'], 'rate_limit')

            evt_entry = [e for e in err_res['entries'] if e['id'].startswith('evt_')][0]
            self.assertNotIn('sk-secretkey9988776655', evt_entry['detail']['traceback'])
            self.assertIn('[redacted]', evt_entry['detail']['traceback'])

            intr_res = dlog.query('interrupted', 50)
            self.assertEqual(len(intr_res['entries']), 1)
            self.assertEqual(intr_res['entries'][0]['turn_id'], 't2')

            turn_res = dlog.query('turn', 50)
            self.assertEqual(len(turn_res['entries']), 3)
            t1_entry = [e for e in turn_res['entries'] if e['turn_id'] == 't1'][0]
            self.assertEqual(t1_entry['status'], 'completed')

            # Daily JSONL exists and contains exact 4 records (t1 once, t2 once, evt once, t3 failed once)
            jsonl_files = list((Path(tmp) / 'logs').glob('dialogue-*.jsonl'))
            self.assertEqual(len(jsonl_files), 1)
            lines = [line for line in jsonl_files[0].read_text(encoding='utf-8').splitlines() if line.strip()]
            self.assertEqual(len(lines), 4)

            exported = dlog.export_jsonl(50)
            self.assertEqual(len(exported.strip().splitlines()), 4)

            cleared = dlog.clear()
            self.assertEqual(cleared['total'], 0)
            self.assertEqual(list((Path(tmp) / 'logs').glob('*.jsonl')), [])


class ProviderAndGatewayContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_mode_requires_echo_and_omits_fixed_silence(self):
        from unittest.mock import AsyncMock
        for mode in ('smart_turn_v2','smart_turn'):
            for echo in (mode,'server_vad',None):
                ws=FakeWs([json.dumps(dict(type='session.updated',
                    session=dict(turn_detection=dict(type=echo) if echo else None)))])
                ws.close=AsyncMock()
                conn=QwenConnection(turn_mode=mode,vad_threshold=.65,vad_silence_ms=600)
                conn.ws=ws
                if echo==mode:
                    await conn.connect()
                    self.assertEqual(ws.sent[0]['session']['turn_detection'],dict(type=mode,threshold=.65))
                    await conn.update_vad(.7,400)
                    self.assertEqual(ws.sent[-1]['session']['turn_detection'],dict(type=mode,threshold=.7))
                    await conn.send('input_audio_buffer.append',audio='')
                    self.assertFalse(await conn.update_vad(.5,300))
                else:
                    with self.assertRaises(ProviderError):
                        await conn.connect()
                    ws.close.assert_awaited_once()
                    self.assertIsNone(conn.ws)
        with self.assertRaises(ValueError):QwenConnection(turn_mode='pipecat_v3')

    async def test_provider_warning_and_vad_update(self):
        fake_ws = FakeWs([
            json.dumps({'type': 'error', 'error': {'code': 'response_cancel_not_active', 'message': 'no active response'}}),
            json.dumps({'type': 'error', 'error': {'code': 'input_audio_buffer_clear_empty', 'message': 'empty buffer'}}),
            json.dumps({'type': 'error', 'error': {'type': 'invalid_request_error', 'code': 'invalid_value', 'message': 'Conversation has no active response.', 'param': 'response.cancel'}}),
            json.dumps({'type': 'error', 'error': {'code': 'bad_request', 'message': 'failed with secret-key-123'}}),
        ])
        conn = QwenConnection(vad_threshold=0.65, vad_silence_ms=900)
        conn.ws = fake_ws
        conn.key = 'secret-key-123'

        ev1 = await conn.receive()
        self.assertEqual(ev1['type'], 'provider_warning')
        ev2 = await conn.receive()
        self.assertEqual(ev2['type'], 'provider_warning')
        ev3 = await conn.receive()
        self.assertEqual(ev3['type'], 'provider_warning')
        with self.assertRaises(ProviderError) as ctx:
            await conn.receive()
        self.assertNotIn('secret-key-123', str(ctx.exception))
        self.assertEqual(ctx.exception.raw_error['code'], 'bad_request')

        await conn.update_vad(0.78, 1300)
        self.assertEqual(fake_ws.sent[-1]['type'], 'session.update')
        self.assertEqual(
            fake_ws.sent[-1]['session']['turn_detection'],
            {'type': 'server_vad', 'threshold': 0.78, 'silence_duration_ms': 1300},
        )

    async def test_playback_echo_shield_contract(self):
        import gateway as gw

        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(Path(tmp))
            fake_gw = SimpleNamespace(settings=settings, persona={}, mcp_catalog=[])
            sess = gw.Session(fake_gw, None, 'user')

            self.assertFalse(sess.is_playback_shielded())
            sess.playback_active = True
            self.assertTrue(sess.is_playback_shielded())

            # Within 450ms acoustic tail decay still shields
            sess.playback_active = False
            sess.last_playback_ended_at = time.monotonic()
            self.assertTrue(sess.is_playback_shielded())

            # Past 450ms tail decay stops shielding
            sess.last_playback_ended_at = time.monotonic() - 0.6
            self.assertFalse(sess.is_playback_shielded())

            # Barge-in enabled bypasses shield even during playback
            settings.update({'barge_in_enabled': True})
            sess.playback_active = True
            self.assertFalse(sess.is_playback_shielded())

    async def test_dual_db_gate_and_cached_welcome_isolation(self):
        import base64
        import gateway as gw

        class StubWs:
            closed = False
            def __init__(self):
                self.emitted = []
            async def send_json(self, payload):
                self.emitted.append(payload)

        class StubProvider:
            def __init__(self):
                self.sent = []
            async def send(self, kind, **data):
                self.sent.append((kind, data))

        class StubPresenter:
            generation = 1
            asr = SimpleNamespace(queue=SimpleNamespace(qsize=lambda: 0))
            def __init__(self):
                self.chunks = []
            def flush_talk(self):
                pass
            def enqueue_stream(self, wave, metadata, start=False, end=False, generation=None):
                self.chunks.append((len(wave), metadata, start, end))

        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(Path(tmp))
            settings.update({'barge_in_enabled': True, 'listen_db_threshold': -40, 'barge_in_db_threshold': -24})
            dlog = DialogueLogger(Path(tmp))
            ws = StubWs()
            fay_runner = SimpleNamespace(active_turn_id=None)
            async def get_pcm(phrase):
                return b'\x01\x00' * 1600  # 100ms
            fake_gw = SimpleNamespace(
                settings=settings, persona={}, mcp_catalog=[], dlog=dlog,
                persona_prompt='你是小霖', fay_runner=fay_runner, http=None,
                get_welcome_pcm=get_pcm,
                router=SimpleNamespace(store=SimpleNamespace(audit=lambda *a, **kw: None)),
            )
            sess = gw.Session(fake_gw, ws, 'user')
            sess.p = StubPresenter()
            prov = StubProvider()
            sess.provider = prov
            sess.awake = True
            sess.turn = sess.begin_turn('hello', source='text', skip_log=True)

            # 1. During playback with barge_in_enabled=True, quiet -32 dBFS voice (RMS ~820) must be dropped without interrupting!
            quiet_pcm = struct.pack('<' + 'h' * 1600, *([820, -820] * 800))
            sess.playback_active = True
            await sess.audio(quiet_pcm)
            self.assertEqual(len(prov.sent), 0)
            self.assertTrue(sess.playback_active)

            # 2. Loud -14 dBFS voice (RMS ~6500) < 400ms (3 frames = 300ms) waits without interrupting
            loud_pcm = struct.pack('<' + 'h' * 1600, *([6500, -6500] * 800))
            for _ in range(3):
                await sess.audio(loud_pcm)
            self.assertTrue(sess.playback_active)
            self.assertEqual(len(prov.sent), 0)

            # 3. 4th loud frame hits 400ms -> interrupts & flushes all 4 preroll frames to provider
            await sess.audio(loud_pcm)
            self.assertFalse(sess.playback_active)
            appends = [d for k, d in prov.sent if k == 'input_audio_buffer.append']
            self.assertEqual(len(appends), 4)

            # 4. Idle listening zero-fills audio below listen_db_threshold (-40 dBFS => RMS ~327) instead of dropping
            sess.user_speaking = False
            sess.last_playback_ended_at = 0.0
            prov.sent.clear()
            sub_floor_pcm = struct.pack('<' + 'h' * 1600, *([80, -80] * 800))
            await sess.audio(sub_floor_pcm)
            self.assertEqual(len(prov.sent), 1)
            self.assertEqual(base64.b64decode(prov.sent[0][1]['audio']), bytes(len(sub_floor_pcm)))

            # 5. _play_cached_welcome never mutates provider session instructions
            prov.sent.clear()
            sess.begin_turn(skip_log=True)
            await sess._play_cached_welcome(sess.turn, WELCOME_RESPONSES[0])
            self.assertFalse(any(k == 'session.update' for k, _ in prov.sent))
            self.assertEqual(len(sess.p.chunks), 1)

            # 6. playback emits ~240ms subtitle_progress & playing_progress via both frame counter and explicit played_ms
            jid = sess.response
            await sess.playback({'id': jid, 'generation': 1, 'status': 'start'})
            for _ in range(13):
                await sess.playback({'id': jid, 'generation': 1})
            await sess.playback({'id': jid, 'generation': 1, 'played_ms': 600})
            sub_events = [e for e in ws.emitted if e['type'] == 'subtitle_progress']
            progress_events = [e for e in ws.emitted if e['type'] == 'playing_progress']
            self.assertGreaterEqual(len(sub_events), 3)
            self.assertEqual(sub_events[-1]['played_ms'], 600)
            self.assertEqual(progress_events[-1]['played_ms'], 600)

    async def test_speech_started_gate_wake_db_and_audio_cap_graceful(self):
        import audioop
        import base64
        import gateway as gw

        class StubWs:
            closed = False
            def __init__(self):
                self.emitted = []
            async def send_json(self, payload):
                self.emitted.append(payload)

        class SeqProvider:
            def __init__(self, events):
                self.events = list(events)
                self.sent = []
            async def send(self, kind, **data):
                self.sent.append((kind, data))
            async def receive(self):
                if self.events:
                    return self.events.pop(0)
                await asyncio.sleep(0.05)
                raise asyncio.CancelledError()
            async def close(self):
                pass

        class StubPresenter:
            generation = 1
            motion = None
            def __init__(self, qsize=0):
                self._qsize = qsize
                self.asr = SimpleNamespace(queue=SimpleNamespace(qsize=lambda: self._qsize))
                self.chunks = []
            def flush_talk(self):
                pass
            def request_motion(self, action):
                pass
            def enqueue_stream(self, wave, metadata, start=False, end=False, generation=None):
                self.chunks.append((len(wave), metadata, start, end))

        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(Path(tmp))
            settings.update({'barge_in_enabled': False, 'listen_db_threshold': -40})
            dlog = DialogueLogger(Path(tmp))
            ws = StubWs()
            fake_gw = SimpleNamespace(
                settings=settings, persona={}, mcp_catalog=[], dlog=dlog,
                persona_prompt='你是小霖', fay_runner=SimpleNamespace(active_turn_id=None), http=None,
                router=SimpleNamespace(current=lambda t: True, store=SimpleNamespace(audit=lambda *a, **kw: None)),
            )
            sess = gw.Session(fake_gw, ws, 'user')
            sess.p = StubPresenter(qsize=0)
            sess.awake = True
            sess.wake_listening = True
            sess.last_playback_ended_at = time.monotonic() - 1.0
            prov = SeqProvider([{'type': 'input_audio_buffer.speech_started', 'item_id': 'item_1'}])
            sess.provider = prov
            try:
                await sess.receive_provider()
            except asyncio.CancelledError:
                pass
            self.assertTrue(sess.user_speaking)
            self.assertEqual(sess.last_playback_ended_at, 0.0)

            # Soft -43 dBFS syllable mid-sentence must NOT be hard-zeroed
            amp43 = rms_from_db(-43)
            soft_pcm = struct.pack('<' + 'h' * 1600, *([amp43, -amp43] * 800))
            await sess.audio(soft_pcm)
            sent_pcm = base64.b64decode(prov.sent[-1][1]['audio'])
            self.assertGreater(audioop.rms(sent_pcm, 2), 0)

            # Wake listening must honor listen_db_threshold=-25 against -35 dBFS ambient noise
            settings.update({'listen_db_threshold': -25})
            await sess.apply_voice_settings()
            sess.awake = False
            sess.wake_listening = True
            amp35 = rms_from_db(-35)
            noisy_pcm = struct.pack('<' + 'h' * 1600, *([amp35, -amp35] * 800))
            for _ in range(15):
                await sess.audio(noisy_pcm)
            self.assertEqual(sess.wake_checks, 0)

            # Custom wake word in Settings drives detect_wake & emits custom wake_state/wake_detected
            settings.update({'wake_word': '小智小智'})
            sess.awake = False
            sess.wake_listening = True
            sess.started_called = False
            async def stub_start():
                sess.started_called = True
            sess.start = stub_start
            class _Resp:
                status = 200
                async def __aenter__(self): return self
                async def __aexit__(self, *a): pass
                def raise_for_status(self): pass
                async def json(self): return {'text': '小智小智，介绍下产品', 'inference_seconds': 0.12}
            class _StubHttp:
                def post(self, *a, **kw): return _Resp()
            fake_gw.http = _StubHttp()
            text_calls = []
            async def stub_text(val, from_wake=False, source=None):
                text_calls.append((val, from_wake))
            sess.text = stub_text
            ws.emitted.clear()
            await sess.detect_wake(b'\x00\x00' * 1600, sess.wake_epoch)
            self.assertTrue(sess.awake)
            self.assertTrue(sess.started_called)
            self.assertEqual(text_calls, [('介绍下产品', True)])
            self.assertTrue(any(e['type'] == 'wake_detected' and e['word'] == '小智小智' for e in ws.emitted))

            # Queue > 4500 frames caps gracefully instead of raising RuntimeError
            sess.awake = True
            sess.p._qsize = 4600
            delta_b64 = base64.b64encode(b'\x10\x00' * 480).decode()
            prov2 = SeqProvider([
                {'type': 'response.created', 'response': {'id': 'r_cap'}},
                {'type': 'response.audio.delta', 'response_id': 'r_cap', 'delta': delta_b64},
                {'type': 'response.done', 'response': {'id': 'r_cap', 'status': 'completed'}},
            ])
            sess.provider = prov2
            sess.turn = sess.begin_turn('long', source='text')
            try:
                await sess.receive_provider()
            except asyncio.CancelledError:
                pass
            self.assertTrue(sess.jobs['r_cap']['audio_capped'])
            self.assertFalse(any(e['type'] == 'error' for e in ws.emitted))

            # Tool-tag leak ("[Tool: coordinate_turn]") suppresses broken audio and auto-recovers with tool_choice='none'
            prov3 = SeqProvider([
                {'type': 'response.created', 'response': {'id': 'r_leak'}},
                {'type': 'response.audio_transcript.delta', 'response_id': 'r_leak', 'delta': '[Tool: coordinate_turn]'},
                {'type': 'response.audio.delta', 'response_id': 'r_leak', 'delta': delta_b64},
                {'type': 'response.audio_transcript.done', 'response_id': 'r_leak', 'transcript': '[Tool: coordinate_turn]'},
                {'type': 'response.done', 'response': {'id': 'r_leak', 'status': 'completed'}},
            ])
            sess.provider = prov3
            sess.turn = sess.begin_turn('你能做什么', source='voice')
            ws.emitted.clear()
            try:
                await sess.receive_provider()
            except asyncio.CancelledError:
                pass
            self.assertTrue(sess.jobs['r_leak'].get('tool_tag_leaked'))
            recover_cmds = [c for c in prov3.sent if c[0] == 'response.create' and c[1].get('response', {}).get('tool_choice') == 'none']
            self.assertEqual(len(recover_cmds), 1)
            self.assertFalse(any(e['type'] == 'assistant_text' for e in ws.emitted))


class ReleaseTransformTest(unittest.TestCase):
    def test_gateway50_string_transforms_compile(self):
        here = Path(__file__).resolve().parent
        gw_src = (here / 'gateway.py').read_text(encoding='utf-8')
        gw_src = gw_src.replace(
            "sys.path.insert(0,str(HERE.parent/'presenter-v2-1080'))",
            "sys.path.insert(0,str(HERE.parent/'presenter-v2-1080'))\nsys.path.insert(0,str(HERE.parent/'presenter-50fps'))",
            1,
        )
        gw_src = gw_src.replace(
            "self.assets=await asyncio.to_thread(self.engine.Assets)",
            "self.assets=await asyncio.to_thread(self.engine.Assets);self.configure_video(self.settings.value['lipsync_backend'])",
            1,
        )
        gw_src = gw_src.replace(
            "return importlib.import_module('musetalk_engine' if backend=='musetalk' else 'live_engine_v2')",
            "return importlib.import_module('musetalk_engine' if backend=='musetalk' else 'engine50')",
            1,
        )
        marker = "    async def settings_api(self,request):"
        self.assertIn(marker, gw_src)
        gw_src = gw_src.replace(
            marker,
            """    @staticmethod
    def configure_video(backend):
        from server import webrtc
        if backend=='wav2lip':
            from encoder50 import configure
            webrtc.VIDEO_PTIME=.02
        else:
            from video_encoder import configure
            webrtc.VIDEO_PTIME=.04
        configure()
"""
            + marker,
            1,
        )
        gw_src = gw_src.replace(
            "self.engine=next_engine;self.assets=next_assets",
            "self.engine=next_engine;self.assets=next_assets\n                if changed:self.configure_video(data['lipsync_backend'])",
            1,
        )
        gw_src = gw_src.replace(
            "profile='presenter-v2-1080',",
            "profile='presenter-formal-50fps',video_fps=50 if self.settings.value['lipsync_backend']=='wav2lip' else 25,"
            "material_version=getattr(self.assets,'transition_plan',None).get('version') if getattr(self.assets,'transition_plan',None) else None,",
            1,
        )
        gw_src = gw_src.replace(
            "lipsync_decoder='original',",
            "lipsync_decoder='original',lipsync_model='xiaolin-dit-v2-256gan' if self.settings.value['lipsync_backend']=='wav2lip' else 'musetalk-1.5',",
            1,
        )
        for needle in ("'engine50'", "configure_video", "xiaolin-dit-v2-256gan", "material_version"):
            self.assertIn(needle, gw_src)
        compile(gw_src, 'gateway50.py', 'exec')


if __name__ == '__main__':
    unittest.main(verbosity=2)
