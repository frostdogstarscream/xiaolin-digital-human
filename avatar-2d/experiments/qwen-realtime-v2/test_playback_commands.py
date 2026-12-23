"""Playback-only command segmentation, echo avoidance and late ASR fencing."""
import asyncio
import io
import unittest
import wave
from collections import Counter
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import gateway50 as gw
from human_turn_helpers import playback_command
from wake_gate import PlaybackCommandBuffer

WORD = '你好范总'


def sample(value):
    return value.to_bytes(2, 'little', signed=True) * 320


class CommandPolicy(unittest.TestCase):
    def test_quiet_speech_requires_an_exact_command(self):
        for text in ('停止回复。', '暂停', '打断', '停一下'):
            self.assertEqual(playback_command(text, WORD, '示例馆', quiet=True), 'stop')
        for text in ('停', '你好范总，示例馆几个人', '等一下', '打断了别人的讲话',
                     '停止回复是什么意思？', '停止回复，示例馆有多少展项？', '周围人说话'):
            self.assertIsNone(playback_command(text, WORD, '', quiet=True), text)

    def test_quoted_speaker_output_and_commands_are_distinct(self):
        for quiet in (True, False):
            self.assertIsNone(playback_command('停止回复。', WORD, '请说“停止，回复”', quiet=quiet))
            self.assertIsNone(playback_command('你好范总，停一下', WORD, '停一下', quiet=quiet))
            self.assertIsNone(playback_command('我想问问该怎么打断。', WORD, '', quiet=quiet))
        self.assertEqual(playback_command('打断一下，介绍一下团队', WORD, '', quiet=False), 'question')
        self.assertEqual(playback_command('你好范总，介绍一下团队', WORD, '', quiet=False), 'question')

    def test_preroll_does_not_eat_a_soft_consonant(self):
        b = PlaybackCommandBuffer(420)
        owner = object()
        levels = [310] * 5 + [1200] * 8 + [220] * 2 + [900] * 6 + [0] * 21
        for v in levels:
            phrase, quiet = b.feed_command(sample(v), v, owner, -24, -40)
        self.assertTrue(quiet)
        self.assertEqual(phrase, b''.join(sample(v) for v in levels))
        self.assertFalse(b.parts)

    def test_no_cross_response_preroll_or_loudness(self):
        b = PlaybackCommandBuffer(420)
        first, second = object(), object()
        for _ in range(12):
            b.feed_command(sample(4000), 4000, first, -24, -40)
        for v in [900]*11 + [0]*21:
            phrase, quiet = b.feed_command(sample(v), v, second, -24, -40)
        self.assertTrue(quiet)
        self.assertEqual(phrase, sample(900)*11 + sample(0)*21)


class CommandOwnership(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = dict(avatar_id="peizong", model=gw.SEED_MODEL, wake_word=WORD)
        self.result = AsyncMock(return_value={'text': '停止回复。'})
        self.http = Mock()
        context = self.http.post.return_value
        context.__aenter__ = AsyncMock(return_value=NS(raise_for_status=Mock(), json=self.result))
        context.__aexit__ = AsyncMock(return_value=False)
        self.gateway = NS(settings=NS(value=self.cfg), dlog=Mock(), http=self.http,
                          lifecycle_counts=Counter(), fay_runner=None)
        self.make_session()

    def make_session(self, enabled=True):
        with patch.object(gw.kiosk,'PEIZONG',enabled), patch.dict(gw.os.environ, PEIZONG_GUARDED_STOP='1'):
            self.s = s = gw.Session(self.gateway, NS(closed=False, send_json=AsyncMock()), 'test')
        s.provider = NS(send=AsyncMock(), append_pcm=Mock())
        s.turn = dict(id='first', source='voice')
        s.response = 'one'
        s.jobs['one'] = dict(id='one', turn=s.turn, text='介绍示例馆', audio_bytes=48000)
        s.awake = s.wake_listening = s.playback_active = True

    async def feed(self, volume=1000):
        for level in [volume]*16 + [0]*22:
            await self.s.audio(sample(level))
        if self.s.stop_cmd_task:
            await self.s.stop_cmd_task
        if self.s.background:
            await asyncio.gather(*self.s.background)

    async def test_quiet_recognised_stop_ack_no_pcm_to_model(self):
        await self.feed()
        self.assertTrue(self.s.turn['cancelled'])
        self.s.ws.send_json.assert_awaited_once_with(dict(type='interrupted', source='voice'))
        self.s.provider.append_pcm.assert_not_called()
        self.assertEqual(self.s.lifetime.counts['quiet_stops'],1)
        self.assertIsNone(self.s.response)
        self.assertTrue(self.s.awake)

    async def test_followup_is_the_original_audio_once_with_no_text_api(self):
        self.result.return_value = dict(text='打断一下，示例馆有多少展项？')
        await self.feed(3000)
        with wave.open(io.BytesIO(self.http.post.call_args.kwargs['data'])) as audio:
            pcm = audio.readframes(audio.getnframes())
        self.assertEqual(pcm, sample(3000)*16 + sample(0)*21)
        # The 22nd silent packet arrived while local ASR was pending.
        self.s.provider.append_pcm.assert_called_once_with(pcm+sample(0),history=True)
        self.assertFalse(self.s.is_playback_shielded())

    async def test_noise_and_other_role_never_open_extra_asr(self):
        await self.feed(500)
        self.make_session(False)
        await self.feed()
        self.http.post.assert_not_called()
        self.s.ws.send_json.assert_not_awaited()

    async def test_timeout_does_not_end_the_reply_or_block_retry(self):
        self.result.side_effect = [asyncio.TimeoutError(), dict(text='打断')]
        await self.feed()
        self.assertEqual(self.s.lifetime.counts['command_asr_errors'],1)
        self.assertTrue(self.s.playback_active)
        await self.feed()
        self.assertTrue(self.s.turn['cancelled'])

    async def test_asr_finishes_during_new_playback_or_after_session_change(self):
        for side_effect in ('turn','job','provider','wake','end','close'):
            with self.subTest(side_effect=side_effect):
                self.make_session()
                s = self.s
                async def delayed():
                    await asyncio.sleep(0)
                    if side_effect=='turn':
                        s.turn = s.turn.copy()
                    if side_effect=='job':
                        s.jobs['one'] = s.jobs['one'].copy()
                    if side_effect=='provider':
                        s.provider = object()
                    if side_effect=='wake':
                        s.wake_epoch += 1
                    if side_effect=='end':
                        s.jobs['one']['ended_at'] = 42.
                    if side_effect=='close':
                        s.closed = True
                    return dict(text='停止回复')
                self.result.side_effect = delayed
                await self.feed()
                s.ws.send_json.assert_not_awaited()
                self.assertTrue(s.playback_active)
                self.assertFalse(s.turn.get('cancelled'))

    async def test_second_phrase_arrives_while_recognizer_is_busy(self):
        for command in ('打断一下。', '你好，樊总。'):
            with self.subTest(command=command):
                self.make_session()
                entered, release = asyncio.Event(), asyncio.Event()
                async def slow():
                    entered.set()
                    await release.wait()
                    return dict(text=command)
                self.result.side_effect = slow
                for v in [2600]*12 + [0]*21:
                    await self.s.audio(sample(v))
                await asyncio.wait_for(entered.wait(), .4)
                for v in [0] * 3 + [1300] * 11:
                    await self.s.audio(sample(v))
                release.set()
                await asyncio.wait_for(self.s.stop_cmd_task, .6)
                self.s.provider.append_pcm.assert_called_once_with(
                    sample(0)*3 + sample(1300)*11, history=True)
                self.assertIsNone(self.s.commands.probe)
                self.assertFalse(self.s.is_playback_shielded())

    async def test_next_phrase_starts_after_ack_within_echo_shield(self):
        for v in [2600]*14 + [0]*21:
            await self.s.audio(sample(v))
        await asyncio.sleep(.02)
        self.assertTrue(self.s.is_playback_shielded())
        self.s.ws.send_json.assert_awaited_once()
        for v in [0]*4 + [1500]*5:
            await self.s.audio(sample(v))
        await asyncio.wait_for(self.s.stop_cmd_task, .5)
        self.s.provider.append_pcm.assert_called_once_with(
            sample(0)*4 + sample(1500)*5, history=True)

    async def test_bare_wake_during_playback_waits_for_a_question(self):
        self.result.return_value = dict(text='你好，樊总。')
        await self.feed()
        self.s.ws.send_json.assert_not_awaited()
        self.s.provider.append_pcm.assert_not_called()
        self.assertTrue(self.s.playback_active)
