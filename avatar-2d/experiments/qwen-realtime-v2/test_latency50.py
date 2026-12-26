"""Offline tests for the actual 50 fps gateway. No ASR, GPU or provider traffic."""
import asyncio
import base64
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import gateway50 as gw
from capabilities import Settings
from fay_bridge import FayVoiceBuffer
from wake_gate import PcmTail, WakeBuffer


def packet(level=3500, ms=40):
    return struct.pack('<h', level) * (16 * ms)


class AudioTests(unittest.TestCase):
    def test_adaptive_nvenc_retains_context_and_passes_keyframes(self):
        class Base:
            def _encode_frame(self,frame,force_keyframe):
                yield frame,force_keyframe
        enc=gw.adaptive_nvenc(Base)()
        ctx=SimpleNamespace(width=1080,height=1920,bit_rate=4000000)
        enc.codec=ctx
        frame=SimpleNamespace(width=1080,height=1920)
        for target,expected in ((4220000,4000000),(1800000,1800000),(5600000,5600000)):
            enc.target_bitrate=target
            self.assertEqual(list(enc._encode_frame(frame,True)),[(frame,True)])
            self.assertIs(enc.codec,ctx)
            self.assertEqual(ctx.bit_rate,expected)
        frame.width=720
        enc.target_bitrate=2000000
        list(enc._encode_frame(frame,False))
        self.assertEqual(ctx.bit_rate,5600000)

    def test_nvenc_readonly_bitrate_delegates_to_original_encoder(self):
        class Context:
            width=1080
            height=1920
            @property
            def bit_rate(self):return 4000000
        class Base:
            def _encode_frame(self,frame,force_keyframe):
                yield b'fallback'
        enc=gw.adaptive_nvenc(Base)()
        enc.codec=Context()
        enc.target_bitrate=2000000
        self.assertEqual(list(enc._encode_frame(Context(),False)),[b'fallback'])

    def test_initial_pcm_preserves_quiet_consonants_and_guard(self):
        pcm=lambda ms,level:struct.pack('<h',level)*(24*ms)
        raw=pcm(109,15)+pcm(6,18)+pcm(285,3200)
        trimmed,ms,lead=gw.initial_pcm(raw,True)
        self.assertEqual((ms,lead),(80,115))
        self.assertEqual(trimmed,raw[80*48:])
        self.assertEqual(gw.initial_pcm(raw,False),(raw,0,115))
        self.assertEqual(gw.initial_pcm(pcm(230,0)+pcm(170,-32768),True)[1],160)
        for head in (b'',b'x',pcm(400,0),pcm(400,50),pcm(400,-32768),
                     pcm(3,17)+pcm(90,0)+pcm(100,1000)):
            self.assertEqual(gw.initial_pcm(head,True)[:2],(head,0))

    def test_interruption_uses_provider_clock_only_for_matched_item(self):
        state=SimpleNamespace(jobs={'answer':dict(item_id='speech',trim_ms=80)})
        self.assertEqual(gw.Session.upstream_position(state,'speech',320),400)
        self.assertEqual(gw.Session.upstream_position(state,'other',320),320)

    def test_render_breakdown_sums_to_elapsed_and_accepts_older_renderer(self):
        job=dict(first_pcm_at=1.,first_enqueue_at=1.001,first_play_at=1.203)
        event=dict(_read_at=1.04,_render_at=1.12,_inferred_at=1.15,_pushed_at=1.16)
        parts=gw.render_timing(job,event)
        self.assertEqual(sum(parts.values()),203)
        self.assertEqual(parts['lookahead_ms'],80)
        self.assertEqual(parts['rtc_queue_ms'],43)
        self.assertEqual(gw.render_timing(job,{}),{})

    def test_xiaolin_converts_1080p_without_mutating_cached_pixels(self):
        import numpy as np
        import queue
        player=SimpleNamespace(video=SimpleNamespace(_queue=queue.Queue()))
        frame=np.zeros((1920,1080,3),np.uint8)
        frame[:960,:,2]=255
        frame.flags.writeable=False
        gw.XiaolinPlayer.push_video(player,frame)
        video,_=player.video._queue.get_nowait()
        self.assertEqual((video.width,video.height,video.format.name),(1080,1920,'yuv420p'))
        converted=video.to_ndarray(format='bgr24')
        self.assertGreater(converted[50,50,2],245)
        self.assertLess(converted[1020,50].max(),4)

    def test_preroll_in_milliseconds(self):
        for ms in (40, 100):
            buf = WakeBuffer(silence_ms=600)
            for _ in range(10):
                buf.feed(packet(0, ms))
            for _ in range(400 // ms):
                buf.feed(packet(3500, ms))
            for _ in range(600 // ms):
                pcm = buf.feed(packet(0, ms))
            self.assertEqual(len(pcm), (300 + 400 + 600) * 32)
        tail = PcmTail(5000)
        tail.append(packet(ms=5100))
        self.assertEqual(len(tail.take()), 160000)
        self.assertFalse(tail.data)

    def test_fay_onset_and_silence(self):
        for ms in (40, 100):
            for delay in (500, 600, 900):
                buf = FayVoiceBuffer(silence_ms=delay)
                for _ in range(10):
                    buf.feed(packet(0, ms))
                for i in range(0, 300, ms):
                    started, _ = buf.feed(packet(3500, ms))
                    self.assertEqual(started, i + ms >= 300)
                for i in range(0, delay, ms):
                    _, result = buf.feed(packet(0, ms))
                    self.assertEqual(bool(result), i + ms >= delay)
                self.assertEqual(len(result), (400 + i + ms) * 32)

    def test_fresh_50fps_and_saved_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Settings(Path(tmp), default_vad_ms=gw.DEFAULT_VAD_MS)
            self.assertEqual(s.value['vad_silence_ms'], 600)
            self.assertEqual(s.value['wake_silence_ms'], 900)
            for ms in (500, 900, 1300):
                s.update({'vad_silence_ms': ms})
                restored = Settings(Path(tmp), default_vad_ms=gw.DEFAULT_VAD_MS)
                self.assertEqual(restored.value['vad_silence_ms'], ms)


class NegotiationTests(unittest.IsolatedAsyncioTestCase):
    async def test_h264_priority_before_offer_is_consumed(self):
        from aiortc import RTCConfiguration,RTCPeerConnection,AudioStreamTrack,VideoStreamTrack
        config=RTCConfiguration(iceServers=[])
        caller=RTCPeerConnection(config)
        server=RTCPeerConnection(config)
        try:
            caller.addTransceiver("audio", direction="recvonly")
            caller.addTransceiver("video", direction="recvonly")
            # Exercise real offer parsing and answer generation without binding
            # ICE sockets or starting codecs. The release probe tests media flow.
            offer = await caller.createOffer()
            server.setLocalDescription = AsyncMock()
            tracks = SimpleNamespace(audio=AudioStreamTrack(), video=VideoStreamTrack())
            await gw.negotiate_media(server, tracks, offer.sdp)
            await asyncio.sleep(0)
            answer = server.setLocalDescription.await_args.args[0]
            self.assertEqual(gw.selected_video_codec(answer.sdp), "H264")
        finally:
            await server.close()
            await caller.close()


class WakeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = Settings(Path(tmp.name), default_vad_ms=gw.DEFAULT_VAD_MS)
        settings.update({'gestures_enabled': False})
        self.recognized = asyncio.Future()
        self.connected = asyncio.Event()
        self.connecting = asyncio.Event()
        self.queued = asyncio.Event()
        self.events = []
        self.sent = []
        self.transcript = '小霖小霖'

        async def send_json(event):
            self.events.append(event)

        async def send(kind, **kwargs):
            if kind == 'input_audio_buffer.append':
                self.sent.append(base64.b64decode(kwargs['audio']))
                await asyncio.sleep(0)

        async def recognize():
            await self.recognized
            return {'text': self.transcript}

        self.provider = SimpleNamespace(send=send, close=AsyncMock(), update_vad=AsyncMock())

        async def start():
            self.connecting.set()
            await self.connected.wait()
            self.s.provider = self.provider

        async def get_pcm(phrase, avatar_id):
            return self.gateway.welcome_cache[avatar_id, phrase]

        response = SimpleNamespace(raise_for_status=Mock(), json=recognize)
        ctx = AsyncMock()
        ctx.__aenter__.return_value = response
        self.gateway = SimpleNamespace(
            settings=settings, http=SimpleNamespace(post=Mock(return_value=ctx)),
            dlog=Mock(), fay_runner=SimpleNamespace(active_turn_id=None),
            refresh_fay_state=AsyncMock(), get_welcome_pcm=get_pcm,
            welcome_cache={('xiaolin', gw.SHORT_WELCOME): packet(ms=400),
                           ('xiaolin', gw.WELCOME_RESPONSES[0]): packet(ms=1000),
                           ('peizong', gw.WELCOME_RESPONSES[1]): packet(ms=800)})
        self.s = gw.Session(self.gateway, SimpleNamespace(closed=False, send_json=send_json), 'anon')
        self.s.p = SimpleNamespace(generation=1, flush_talk=Mock(), asr=SimpleNamespace(queue=asyncio.Queue()),
                                   enqueue_stream=lambda *a, **kw: self.queued.set())
        self.s.start = start
        self.s.refresh_instruction = AsyncMock()
        self.s.wake_listening = True

    async def asyncTearDown(self):
        await self.s.stop_listening()
        if self.s.background:
            await asyncio.gather(*list(self.s.background))
        # The shared timing writer runs off the event loop. It must be done
        # with this test's temporary directory before unittest releases it.
        await gw.drain()

    async def trigger(self):
        for _ in range(8):
            await self.s.audio(packet())
        for _ in range(23):
            await self.s.audio(packet(0))
        await asyncio.sleep(0)
        self.assertTrue(self.s.collecting_wake)

    async def test_negative_wake_check_keeps_later_utterance_once(self):
        self.s.commands.guarded = True
        self.transcript = '天气不错'
        await self.trigger()
        first = self.s.wake_task
        for frame in [packet()]*8 + [packet(0)]*24:
            await self.s.audio(frame)
        self.recognized.set_result(True)
        await first
        self.assertIsNot(first, self.s.wake_task)
        await self.s.wake_task
        self.assertEqual(self.s.wake_checks, 2)
        self.assertFalse(self.s.awake)
        self.assertFalse(self.s.collecting_wake)
        self.assertFalse(self.s.wake_pending.data)

    async def test_preconnect_scoped_to_current_wake_and_released_without_input(self):
        self.gateway.transport=SimpleNamespace(trial='stable')
        self.gateway.settings.value['model']=gw.MODEL
        self.s.acceptance=True
        link=SimpleNamespace(open_link=AsyncMock(),close=AsyncMock())
        with patch.object(gw,'QwenConnection',return_value=link) as factory:
            self.s.prepare_voice_link('peizong',20)
            await asyncio.sleep(0)
            self.s.prepare_voice_link('peizong',21)
            factory.assert_called_once_with(model=gw.MODEL)
            link.open_link.assert_awaited_once_with()
            await asyncio.create_task(self.s.release_voice_link())
            link.close.assert_not_awaited()
            await self.s.release_voice_link()
            link.close.assert_awaited_once()
            self.assertIsNone(self.s._warm)
            self.s.prepare_voice_link('peizong',22)
            self.assertIsNone(self.s._warm)

    async def test_flash_idle_advance_never_trims_audio_or_arms_for_text(self):
        self.gateway.transport=SimpleNamespace(trial='stable')
        self.s.p.asr.advance_idle=True
        for trial,source,ms,eligible in ((False,'voice',400,False),(True,'text',400,False),
                                         (True,'voice',399,False),(True,'voice',400,True)):
            self.s.acceptance=trial
            raw=b'\x55\xaa'*(24*ms)
            job={'turn':dict(model=gw.MODEL,source=source)}
            with patch.object(gw,'AVATARS',('peizong',)):
                self.assertIs(self.s.first_voice_chunk(job,raw),raw)
            self.assertEqual(job.get('burst_head',False),eligible)

    async def test_wake_retries_only_transient_local_recognition_in_trial(self):
        self.gateway.transport=SimpleNamespace(trial='stable')
        self.s.acceptance=True
        for code in (400,401,429,500,502,503,504):
            error=gw.aiohttp.ClientResponseError(None,(),status=code)
            self.s._wake_transcript=AsyncMock(side_effect=[error,{'text':'ok'}])
            if code>=500:
                self.assertEqual(await self.s.recognize_wake(b'input',20),{'text':'ok'})
                second=self.s._wake_transcript.await_args_list[1].args
                self.assertEqual(second[0],b'input')
                self.assertLess(second[1],20)
            else:
                with self.assertRaises(gw.aiohttp.ClientResponseError):
                    await self.s.recognize_wake(b'input',20)
                self.assertEqual(self.s._wake_transcript.await_count,1)
        self.assertEqual(self.s.lifetime.counts['wake_asr_retry_ok'],4)

    async def test_stale_wake_or_short_probe_never_retries(self):
        self.gateway.transport=SimpleNamespace(trial='stable')
        self.s.acceptance=True
        async def retire(*args):
            self.s.wake_epoch+=1
            raise gw.aiohttp.ClientConnectionError()
        self.s._wake_transcript=AsyncMock(side_effect=retire)
        self.assertEqual(await self.s.recognize_wake(b'old',20),{})
        with self.assertRaises(gw.aiohttp.ClientConnectionError):
            await self.s.recognize_wake(b'prefix',.85)
        self.s.acceptance=False
        with self.assertRaises(gw.aiohttp.ClientConnectionError):
            await self.s.recognize_wake(b'base',20)
        self.assertEqual(self.s._wake_transcript.await_count,3)

    async def test_parallel_short_welcome_and_echo_shield(self):
        await self.trigger()
        self.recognized.set_result(True)
        await asyncio.wait_for(self.queued.wait(), 1)
        self.assertTrue(self.connecting.is_set())
        self.assertFalse(self.s.wake_task.done())
        self.assertEqual(self.s.jobs[self.s.response]['text'], gw.SHORT_WELCOME)
        await self.s.playback(dict(id=self.s.response, generation=1, status='start'))
        event = next(x for x in self.events if x['type'] == 'playing')
        self.assertEqual(event['timing']['source'], 'welcome')
        self.assertIn('wake_check_to_play_ms', event['timing'])
        await self.s.audio(packet())
        self.connected.set()
        await self.s.wake_task
        self.assertFalse(self.sent)
        self.assertTrue(self.s.playback_active)

    async def test_during_check_and_connection_keeps_order(self):
        await self.trigger()
        await self.s.audio(packet(2400))
        self.recognized.set_result(True)
        await asyncio.wait_for(self.connecting.wait(), 1)
        await self.s.audio(packet(2600))
        self.connected.set()
        await asyncio.sleep(0)
        await self.s.audio(packet(2800))
        await self.s.wake_task
        self.assertEqual(self.sent, [packet(2400), packet(2600), packet(2800)])
        self.assertFalse(self.queued.is_set())
        self.assertFalse(self.s.wake_pending.data)

    async def test_delayed_provider_preserves_speech_after_welcome_echo_tail(self):
        await self.trigger()
        self.recognized.set_result(True)
        await asyncio.wait_for(self.queued.wait(),1)
        frame = dict(id=self.s.response, generation=1)
        with patch.object(gw, 'write_playback'):
            await self.s.playback(dict(frame, status='start'))
            await self.s.audio(packet(1900))
            await self.s.playback(dict(frame, end=True))
        await self.s.audio(packet(2100))  # still inside the echo shield
        self.s.last_playback_ended_at -= gw.ECHO_TAIL_SECONDS + .1
        await self.s.audio(packet(2500))
        await self.s.audio(packet(2700))
        self.connected.set()
        await self.s.wake_task
        self.assertEqual(self.sent,[packet(2500),packet(2700)])
        self.assertFalse(self.s.wake_pending.data)

    async def test_speech_before_welcome_playback_wins(self):
        await self.trigger()
        self.recognized.set_result(True)
        await asyncio.wait_for(self.queued.wait(), 1)
        welcome = self.s.response
        await self.s.audio(packet())
        self.connected.set()
        await self.s.wake_task
        await self.s.playback(dict(id=welcome, generation=1, status='start'))
        self.assertFalse(self.s.playback_active)
        self.assertEqual(self.sent, [packet()])
        self.assertFalse(self.s.is_playback_shielded())

    async def test_no_wake_match_discards_audio(self):
        self.transcript = '普通环境语音'
        await self.trigger()
        await self.s.audio(packet())
        self.recognized.set_result(True)
        await self.s.wake_task
        self.assertFalse(self.connecting.is_set())
        self.assertFalse(self.s.wake_pending.data)
        self.assertFalse(self.s.awake)

    async def test_question_without_greeting(self):
        self.transcript = '小霖小霖，你叫什么名字'
        await self.trigger()
        self.recognized.set_result(True)
        self.connected.set()
        await self.s.wake_task
        self.assertEqual(self.s.turn['source'], 'wake_question')
        self.assertEqual(self.s.turn['text'], '你叫什么名字')
        self.assertFalse(self.queued.is_set())

    async def test_sleep_during_connection_invalidates_wake(self):
        await self.trigger()
        await self.s.audio(packet())
        self.recognized.set_result(True)
        await asyncio.wait_for(self.connecting.wait(), 1)
        await self.s.sleep_voice()
        self.connected.set()
        self.assertFalse(self.s.awake)
        self.assertFalse(self.s.collecting_wake)
        self.assertFalse(self.s.wake_pending.data)
        self.assertFalse(self.sent)
        self.assertIsNone(self.s.provider)

    async def test_flat_account_rejection_keeps_tool_routing_and_exits_checking(self):
        import json
        import provider

        self.s.pc = SimpleNamespace(connectionState='connected')
        self.s.active_tools = Mock(return_value=[])
        self.s.current_instruction = Mock(return_value='fixture')
        self.s.refresh_lookups = AsyncMock()
        self.gateway.settings.value.update(model=gw.MODEL, dialogue_mode='qwen_realtime')
        self.gateway.mcp_catalog = {'fixture': True}
        sock = SimpleNamespace(response_headers={}, send=AsyncMock(), close=AsyncMock(),
                               recv=AsyncMock(side_effect=[json.dumps({'type': 'session.created'}),
                                   json.dumps({'code': 'Arrearage', 'message': 'private-example'}), EOFError()]))
        del self.s.start
        real_enabled = self.gateway.settings.enabled
        with patch.object(self.gateway.settings, 'enabled', side_effect=lambda k: k=='mcp' or real_enabled(k)), \
                patch.object(provider, 'api_key', return_value='test'), \
                patch.object(provider, 'ws_connect', new=AsyncMock(return_value=sock)) as dial:
            await self.trigger()
            self.recognized.set_result(True)
            await self.s.wake_task
            dial.assert_awaited_once()
        sock.close.assert_awaited_once()
        self.assertTrue(self.s.direct_tools_ok)
        self.assertFalse(self.s.awake or self.s.playback_active or self.s.collecting_wake)
        self.assertFalse(self.s.wake_pending.data)
        self.assertIsNone(self.s.provider)
        self.assertEqual([e['state'] for e in self.events if e['type']=='wake_state'], ['checking','waiting'])
        errors = [e for e in self.events if e['type']=='error']
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]['error_code'], 'Arrearage')
        self.assertNotIn('再说一次', errors[0]['message'])
        self.assertNotIn('private-example', str(self.events))
        self.assertFalse(any(e['type']=='provider_ready' for e in self.events))

    async def test_wake_question_does_not_announce_a_provider_before_connect(self):
        self.transcript = '小霖小霖，现在可以说话吗'
        self.s.start = AsyncMock(side_effect=RuntimeError('offline'))
        await self.trigger()
        self.recognized.set_result(True)
        await self.s.wake_task
        self.assertTrue(any(e.get('has_question') for e in self.events))
        self.assertEqual([e['state'] for e in self.events if e['type']=='wake_state'], ['checking','waiting'])
        self.assertEqual(len([e for e in self.events if e.get('stage')=='wake']), 1)

    async def test_retiring_wake_does_not_report_to_a_new_owner(self):
        self.s.start = AsyncMock(side_effect=RuntimeError('offline'))
        original = self.s.stop_provider
        async def replace(reason):
            await original(reason)
            self.s.wake_epoch += 1
        self.s.stop_provider = replace
        await self.trigger()
        self.recognized.set_result(True)
        await self.s.wake_task
        self.assertFalse(any(e.get('stage')=='wake' for e in self.events))

    async def test_handshake_failure_while_warming_does_not_dial_after_asr(self):
        import provider
        self.s.pc = SimpleNamespace(connectionState='connected')
        self.s.active_tools = Mock(return_value=[])
        self.s.refresh_lookups = AsyncMock()
        self.gateway.settings.value.update(model=gw.MODEL, dialogue_mode='qwen_realtime')
        self.gateway.transport = SimpleNamespace(trial='b3')
        self.s.acceptance = True
        del self.s.start
        link = SimpleNamespace(open_link=AsyncMock(side_effect=provider.ProviderAccountError()),
                               model=gw.MODEL,close=AsyncMock())
        with patch.object(gw, 'QwenConnection', return_value=link) as create, \
                patch.object(gw.ModelBinding, 'create') as second:
            await self.trigger()
            await asyncio.sleep(0)
            self.recognized.set_result(True)
            await self.s.wake_task
        create.assert_called_once()
        second.assert_not_called()
        link.open_link.assert_awaited_once()
        link.close.assert_awaited_once()
        self.assertEqual([e.get('error_code') for e in self.events if e['type']=='error'], ['Arrearage'])
        self.assertIsNone(self.s._warm)

    async def test_new_wake_after_rejection_keeps_only_the_new_audio(self):
        import provider
        self.s.start = AsyncMock(side_effect=provider.ProviderAccountError())
        await self.trigger()
        await self.s.audio(packet(2400))
        self.recognized.set_result(True)
        await self.s.wake_task
        self.assertFalse(self.s.awake)
        self.assertFalse(self.s.wake_pending.data)
        self.assertFalse(self.sent)

        async def connected():
            self.s.provider = self.provider
        self.s.start = connected
        self.recognized = asyncio.Future()
        await self.trigger()
        await self.s.audio(packet(2600))
        self.recognized.set_result(True)
        await self.s.wake_task
        self.assertEqual(self.sent, [packet(2600)])
        self.assertEqual([e.get('state') for e in self.events if e['type']=='wake_state'],
                         ['checking','waiting','checking','awake'])

    async def test_question_retired_mid_connect_is_never_sent(self):
        self.transcript = '小霖小霖，现在可以说话吗'
        self.provider.send = AsyncMock()
        async def retire():
            self.s.wake_epoch += 1
            self.s.provider = self.provider
        self.s.start = retire
        await self.trigger()
        self.recognized.set_result(True)
        await self.s.wake_task
        self.assertTrue(any(e.get('has_question') for e in self.events))
        self.provider.send.assert_not_awaited()
        self.assertFalse(any(e.get('state')=='awake' for e in self.events))

    async def test_failed_connect_clears_greeting(self):
        self.s.start = AsyncMock(side_effect=RuntimeError('offline'))
        await self.trigger()
        self.recognized.set_result(True)
        await self.s.wake_task
        self.assertFalse(self.s.awake or self.s.playback_active)
        self.assertTrue(any(e.get('stage') == 'wake' for e in self.events))

    async def test_peizong_only_uses_own_cache(self):
        self.gateway.settings.update({'avatar_id': 'peizong'})
        self.assertEqual(self.s._welcome_phrase(), gw.WELCOME_RESPONSES[1])

    async def test_barge_in_retains_full_400ms(self):
        self.gateway.settings.update({'barge_in_enabled': True})
        self.s.playback_active = self.s.awake = True
        self.s.provider = self.provider
        for _ in range(9):
            await self.s.audio(packet())
        self.assertFalse(self.sent)
        await self.s.audio(packet())
        self.assertEqual(self.sent, [packet()] * 10)

    async def test_cold_welcome_failure_releases_playback(self):
        self.gateway.welcome_cache.clear()
        self.gateway.get_welcome_pcm = AsyncMock(side_effect=TimeoutError())
        await self.trigger()
        self.connected.set()
        self.recognized.set_result(True)
        await self.s.wake_task
        await self.s.fay_task
        self.assertTrue(self.s.awake and self.s.idle.is_set())
        self.assertFalse(self.s.playback_active)
        self.assertFalse(any(e['type'] == 'assistant_text' for e in self.events))

    async def test_avatar_change_before_asr_returns(self):
        await self.trigger()
        await self.s.audio(packet())
        self.gateway.settings.update({'avatar_id': 'peizong'})
        self.recognized.set_result(True)
        await self.s.wake_task
        self.assertFalse(self.s.awake or self.connecting.is_set())
        self.assertFalse(self.s.wake_pending.data)

    async def test_voice_events_reach_playback_with_timings(self):
        events = asyncio.Queue()
        self.provider.receive = events.get
        self.s.provider = self.provider
        self.s.reader = asyncio.create_task(self.s.receive_provider())
        events.put_nowait(dict(type='input_audio_buffer.speech_started', item_id='input'))
        events.put_nowait(dict(type='input_audio_buffer.speech_stopped', item_id='input'))
        events.put_nowait(dict(type='response.created', response={'id': 'resp'}))
        events.put_nowait(dict(type='response.audio.delta', response_id='resp',
                               delta=base64.b64encode(packet()).decode()))
        await asyncio.wait_for(self.queued.wait(), 1)
        await self.s.playback(dict(id='resp', generation=1, status='start'))
        timing = next(x['timing'] for x in self.events if x['type'] == 'playing')
        self.assertEqual(timing['source'], 'voice')
        self.assertEqual(timing['vad_ms'], 600)
        self.assertGreaterEqual(timing['stop_to_pcm_ms'], 0)

    async def test_validation_skips_memory_persona_and_tools(self):
        self.s.validation = True
        self.assertEqual(self.s.active_tools(), [])
        self.assertIn('合成语音', self.s.current_instruction())
        self.assertTrue(self.s.begin_turn()['skip_local_memory'])

    async def inject_events(self,*events):
        self.s.provider=self.provider
        self.provider.receive=AsyncMock(side_effect=[*events,asyncio.CancelledError()])
        await self.s.receive_provider()
        self.assertIs(self.s.provider,self.provider)

    async def start_playback_job(self):
        self.s.begin_turn(skip_log=True)
        await self.s._play_cached_welcome(self.s.turn, gw.WELCOME_RESPONSES[0])
        return dict(id=self.s.response, generation=1)

    async def test_slow_socket_preserves_order_and_exact_playhead(self):
        frame = await self.start_playback_job()
        blocked = asyncio.Event()
        async def slow(event):
            if event['type'] == 'playing':
                await blocked.wait()
            self.events.append(event)
        self.s.ws.send_json = slow
        with patch.object(gw, 'write_playback') as write:
            try:
                self.s._schedule_playback(dict(frame, status='start'))
                await asyncio.sleep(0)
                for _ in range(48):
                    self.s._schedule_playback(frame)
                self.s._schedule_playback(dict(frame, end=True))
                self.s._schedule_playback(dict(frame, end=True))
                await asyncio.sleep(0)
                self.assertEqual(self.s.jobs[frame['id']]['exact_played_ms'], 1000)
                self.assertFalse(self.s.playback_active)
                self.assertEqual(len(self.s.background), 1)
                self.assertFalse(any(e['type']=='playback_done' for e in self.events))
            finally:
                blocked.set()
                await asyncio.gather(*list(self.s.background))
            write.assert_called_once()
        kinds = [e['type'] for e in self.events]
        self.assertEqual(kinds.count('playback_done'), 1)
        self.assertEqual(kinds[-1], 'playback_done')
        self.assertLess(kinds.index('playing'), kinds.index('subtitle_progress'))
        self.assertEqual(self.events[-2]['played_ms'], 1000)

    async def test_normal_frame_clock_skips_per_packet_tasks(self):
        frame = await self.start_playback_job()
        with patch.object(self.s, 'background_task', wraps=self.s.background_task) as task:
            for i in range(50):
                event = dict(frame, status='start') if i==0 else frame
                self.s._schedule_playback(event)
                await asyncio.sleep(0)
                self.assertEqual(self.s.jobs[frame['id']]['exact_played_ms'], (i+1)*20)
            self.assertLessEqual(task.call_count, 5)
            self.assertEqual([e['played_ms'] for e in self.events if e['type']=='playing_progress'],
                             [20,260,500,740,980])

    async def test_interrupt_during_subtitle_cannot_end_new_playback(self):
        frame = await self.start_playback_job()
        await self.s.playback(dict(frame, status='start'))
        async def replace(event):
            self.events.append(event)
            if event['type']=='subtitle_progress':
                self.s.clear_local()
                self.s.begin_turn(skip_log=True)
                self.s.playback_active=True
        self.s.ws.send_json=replace
        with patch.object(gw, 'write_playback') as write:
            await self.s.playback(dict(frame, end=True))
            self.assertTrue(self.s.playback_active)
            self.assertEqual(self.events[-1]['type'],'subtitle_progress')
            write.assert_not_called()

    async def test_cold_welcome_cannot_release_successor(self):
        self.gateway.welcome_cache.clear()
        async def change_owner(*args, **kwargs):
            self.s.begin_turn()
            self.s.response = 'replacement'
            self.s.idle.clear()
            return packet()
        self.gateway.get_welcome_pcm = change_owner
        await self.s._play_cached_welcome(self.s.begin_turn(skip_log=True))
        self.assertFalse(self.s.idle.is_set())
        self.assertFalse(self.queued.is_set())

    async def test_duplicate_start_and_post_eof_audio_are_ignored(self):
        self.s.begin_turn()
        start = dict(type='response.created', response={'id':'unique'})
        delta = dict(type='response.audio.delta', response_id='unique',
                     delta=base64.b64encode(packet()).decode())
        end = dict(type='response.audio.done', response_id='unique')
        self.s.p.enqueue_stream=Mock()
        await self.inject_events(start, delta, start, end, delta, end)
        job = self.s.jobs['unique']
        self.assertEqual(job['audio_bytes'], len(packet()))
        self.assertTrue(job.get('audio_done'))
        calls = self.s.p.enqueue_stream.call_args_list
        self.assertEqual(sum(c.kwargs['start'] for c in calls),1)
        self.assertEqual(sum(c.kwargs['end'] for c in calls),1)
        self.assertTrue(calls[-1].kwargs['end'])
        self.assertEqual(sum(e['type']=='response_started' for e in self.events),1)

    async def test_pcm_split_preserves_all_samples_and_one_terminal_frame(self):
        for count in (480, 960, 1001):
            with self.subTest(samples=count):
                rid = str(count)
                self.s.begin_turn()
                self.s.p.enqueue_stream = Mock()
                raw = struct.pack('<'+'h'*count, *range(count))
                pieces = [raw[:2], raw[2:958], raw[958:]]
                await self.inject_events(
                    dict(type='response.created', response={'id':rid}),
                    *(dict(type='response.audio.delta', response_id=rid,
                           delta=base64.b64encode(piece).decode()) for piece in pieces),
                    dict(type='response.done', response={'id':rid,'status':'completed'}))
                expected, _ = gw.audioop.ratecv(raw,2,1,24000,16000,None)
                calls = self.s.p.enqueue_stream.call_args_list
                wave = gw.np.concatenate([c.args[0] for c in calls])
                self.assertEqual((wave*32768).astype('<i2').tobytes(), expected)
                self.assertEqual(sum(c.kwargs['end'] for c in calls),1)
                self.assertTrue(calls[-1].kwargs['end'])
                self.assertGreater(len(calls[-1].args[0]),0)

    async def test_short_reply_starts_and_ends_in_one_callback(self):
        frame = await self.start_playback_job()
        with patch.object(gw, 'write_playback') as write:
            await self.s.playback(dict(frame, status='start',end=True,played_ms=12))
            await self.s.playback(dict(frame, status='start',end=True,played_ms=12))
            write.assert_called_once()
        self.assertEqual([e['type'] for e in self.events[-4:]],
                         ['playing','subtitle_progress','playing_progress','playback_done'])
        self.assertEqual(self.events[-2]['played_ms'],12)
        self.assertFalse(self.s.playback_active)

    async def test_seed_reference_after_playback_is_not_an_interrupt(self):
        self.s.awake = True
        self.s.duplex_active = lambda: True
        self.s.begin_turn()['completed'] = True
        await self.inject_events(dict(type='input_audio_buffer.speech_started',
                                      item_id='next', overlap=True))
        self.assertFalse(any(e['type']=='interrupted' for e in self.events))
        self.assertTrue(self.s.user_speaking)
        self.s.playback_active = True
        await self.inject_events(dict(type='input_audio_buffer.speech_started',
                                      item_id='overlap', overlap=True))
        self.assertEqual(sum(e['type']=='interrupted' for e in self.events), 1)

    async def test_cancel_before_pcm_never_mutes_continuation(self):
        self.s.awake=True
        self.provider.send=AsyncMock()
        turn=self.s.begin_turn()
        await self.inject_events(dict(type='response.created',response={'id':'r1'}))
        self.provider.send.assert_not_awaited()
        self.assertFalse(self.s.playback_active)
        self.s.p.asr.queue.put_nowait('pending')
        await self.s.audio(packet())
        self.provider.send.assert_awaited_once_with('input_audio_buffer.append',audio=base64.b64encode(packet()).decode())
        done=dict(type='response.done',response={'id':'r1','status':'cancelled'})
        await self.inject_events(done,done)
        self.assertTrue(self.s.idle.is_set() and turn['cancelled'])
        self.assertFalse(self.s.is_playback_shielded())
        self.assertEqual(self.events[-1]['status'],'provider_cancelled')
        await self.s.audio(packet())
        self.assertEqual(self.provider.send.await_count,2)
        await self.s.sleep_voice()
        self.assertEqual([c.kwargs.get('status') for c in self.s.dlog.update_turn.call_args_list],['provider_cancelled'])

    async def test_internal_error_is_not_an_interrupt_or_a_second_user_request(self):
        self.s.awake=True
        self.provider.send=AsyncMock()
        first=self.s.begin_turn(item_id='a')
        trace=first['trace']=Mock()
        failure=dict(type='response.done',response={'id':'r1','status':'failed',
                     'status_details':{'error':{'code':'InternalError'}}})
        await self.inject_events(dict(type='response.created',response={'id':'r1'}),failure,failure)
        trace.finish.assert_called_once_with('failed')
        for key in ('provider_reply_failed','provider_internal_error','provider_failed_before_audio'):
            self.assertEqual(self.s.lifetime.counts[key],1)
        self.provider.send.assert_not_awaited()
        self.assertEqual(sum(e['type']=='error' for e in self.events),1)
        self.assertTrue(self.s.idle.is_set() and first['cancelled'])
        self.assertFalse(self.s.is_playback_shielded())
        await self.inject_events(dict(type='input_audio_buffer.speech_started',item_id='b'),
            dict(type='response.created',response={'id':'r2'}),
            dict(type='response.audio.delta',response_id='r1',delta='irrelevant'),failure)
        self.assertEqual(self.s.response,'r2')
        self.assertIsNot(self.s.turn,first)
        self.assertFalse(self.s.idle.is_set() or self.s.turn.get('cancelled'))
        self.assertEqual(self.s.lifetime.counts['provider_internal_error'],1)
        self.assertEqual(self.s.jobs['r2']['audio_bytes'],0)

    async def test_partial_failure_and_provider_cancellation_have_distinct_counts(self):
        self.s.awake=True
        t=self.s.begin_turn()
        t['trace']=Mock()
        await self.inject_events(dict(type='response.created',response={'id':'partial'}))
        self.s.jobs['partial']['audio_bytes']=960
        await self.inject_events(dict(type='response.done',response={'id':'partial','status':'incomplete',
                                    'status_details':{'error':{'code':'other'}}}))
        t['trace'].finish.assert_called_once_with('failed')
        self.assertEqual(self.s.lifetime.counts['provider_reply_failed'],1)
        self.assertEqual(self.s.lifetime.counts['provider_failed_before_audio'],0)
        self.assertEqual(self.s.lifetime.counts['provider_internal_error'],0)
        self.s.begin_turn()
        await self.inject_events(dict(type='response.created',response={'id':'cancel'}),
            dict(type='response.done',response={'id':'cancel','status':'incomplete',
                 'status_details':{'reason':'turn_detected'}}))
        self.assertEqual(self.s.lifetime.counts['provider_reply_failed'],1)
        self.assertEqual(self.events[-1]['status'],'provider_cancelled')

    async def test_late_cancel_does_not_clear_new_response(self):
        self.s.awake=True
        self.s.begin_turn()
        await self.inject_events(dict(type='response.created',response={'id':'first'}),
            dict(type='input_audio_buffer.speech_started',item_id='next'),
            dict(type='response.created',response={'id':'second'}),
            dict(type='response.done',response={'id':'first','status':'cancelled'}))
        self.assertFalse(self.s.idle.is_set() or self.s.turn['cancelled'])
        self.assertEqual(self.s.response,'second')
        await self.inject_events(dict(type='response.done',response={'id':'second','status':'completed'}))
        self.assertEqual(self.events[-1]['status'],'empty_response')
        self.assertTrue(self.s.idle.is_set())

    async def test_sleep_is_not_manual_interrupt(self):
        self.s.begin_turn()
        await self.s.sleep_voice()
        self.assertEqual(self.s.dlog.update_turn.call_args.kwargs['status'],'idle_sleep')
        await self.s.stop_provider()
        self.s.dlog.update_turn.assert_called_once()

    async def test_actual_speaker_not_response_creation_arms_echo_guard(self):
        self.s.provider=self.provider
        self.s.awake=True
        self.s.begin_turn()
        await self.inject_events(dict(type='response.created',response={'id':'r1'}),
            dict(type='response.audio.delta',response_id='r1',delta=base64.b64encode(packet()).decode()))
        self.assertFalse(self.s.is_playback_shielded())
        await self.s.playback(dict(id='r1',generation=1,status='start'))
        self.assertTrue(self.s.is_playback_shielded())
        await self.s.audio(packet())
        self.assertEqual(self.sent,[])

    async def test_server_timing_and_vad_updates(self):
        self.s.provider = self.provider
        for delay in (900, 600, 500):
            self.gateway.settings.update({'vad_silence_ms': delay})
            await self.s.apply_voice_settings()
            self.provider.update_vad.assert_awaited_with(0.65, delay)
        turn = self.s.begin_turn(source='voice')
        turn.update(speech_stop_at=10., vad_ms=500)
        job = dict(turn=turn, created_at=10.05, first_pcm_at=10.25, first_sound_at=10.28)
        timing = self.s.playback_timing(job)
        self.assertEqual(timing['stop_to_pcm_ms'], 250)
        self.assertEqual(timing['stop_to_created_ms'], 50)
        self.assertEqual(timing['created_to_pcm_ms'], 200)
        self.assertEqual(timing['pcm_to_sound_ms'], 30)
        self.assertFalse(timing['tool_used'])
        turn['filler_started'] = True
        self.assertTrue(self.s.playback_timing(job)['tool_used'])
        self.assertNotIn('text', timing)
