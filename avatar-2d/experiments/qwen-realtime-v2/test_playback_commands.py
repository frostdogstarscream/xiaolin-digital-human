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
        s.provider = NS(send=AsyncMock(), append_pcm=Mock(), input_progress=Mock(return_value=(0,0,0)))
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
        self.s.provider.append_pcm.assert_called_once_with(
            pcm+sample(0),history=True, command_prefixes=('打断', '打断一下'))
        self.assertFalse(self.s.is_playback_shielded())

    async def test_streaming_provider_gets_followup_and_concurrent_tail_once(self):
        self.cfg.update(model=gw.MODEL)
        self.result.return_value = dict(text='打断一下，示例馆有多少展项？')
        packets = []

        async def send(kind, **fields):
            if kind != 'input_audio_buffer.append':
                return
            packets.append(gw.base64.b64decode(fields['audio']))
            if len(packets) == 1:
                await self.s.audio(sample(2500))

        self.s.provider = NS(send=send)
        await self.feed(3000)
        self.assertEqual(b''.join(packets), sample(3000)*16 + sample(0)*22 + sample(2500))
        self.assertIsNone(self.s.turn_watch.followup)

    async def test_only_loud_complete_unquoted_catalog_question_can_interrupt_directly(self):
        phrase = '示例馆有多少展项？'
        self.gateway.router = NS(m31=NS(standalone_question=lambda text: text == phrase))
        for volume, text, playing in [(1000, phrase, '示例馆'), (3000, '多少名党员', '示例馆'),
                                      (3000, phrase, '可以问示例馆有多少展项。')]:
            self.make_session()
            self.result.return_value = dict(text=text)
            self.s.jobs['one']['text'] = playing
            await self.feed(volume)
            self.s.provider.append_pcm.assert_not_called()
            self.assertEqual(self.s.response, 'one')
        self.make_session()
        self.result.return_value = dict(text=phrase)
        await self.feed(3000)
        self.assertTrue(self.s.turn['cancelled'])
        self.s.ws.send_json.assert_awaited_once_with(dict(type='interrupted',source='voice',followup=True))
        self.s.provider.append_pcm.assert_called_once_with(sample(3000)*16 + sample(0)*22, history=True)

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

    async def edge_case(self, onset, continuation=(), *, change=None):
        # Deterministically put the first packets just before the 450 ms
        # boundary, without relying on the OS timer or mic scheduling.
        s = self.s
        s.provider.kiosk_replies = object()
        old = s.provider
        async def before_timeout(probe):
            self.assertTrue(probe.interrupting)
            for v in [0]*9 + list(onset):
                await s.audio(sample(v))
            return False
        with patch("playback_commands.CommandProbe.heard_followup", before_timeout):
            for v in [2600]*14+[0]*21:
                await s.audio(sample(v))
            for _ in range(40):
                await asyncio.sleep(0)
                probe = s.commands.probe
                if probe and probe.continuation_floor is not None:
                    break
            self.assertIsNotNone(probe.continuation_floor)
            if change:
                change(s)
            for v in continuation:
                await s.audio(sample(v))
            await asyncio.wait_for(s.stop_cmd_task, .6)
            await asyncio.gather(*s.background)
        return old

    async def test_unconfirmed_onset_bridges_echo_shield_once(self):
        for n in (1, 2, 3, 4):
            with self.subTest(ms=20*n):
                self.make_session()
                start = [410] + [1600]*(n-1)
                s = self.s
                old = await self.edge_case(start, [1800])
                old.append_pcm.assert_called_once_with(
                    b''.join(sample(v) for v in start + [1800]), history=True)
                self.assertIsNone(s.turn_watch.followup)
                self.assertIsNone(s.commands.probe)
                # Only accumulated nontrivial speech arms the post-stop check.
                for _ in range(12-n):
                    await s.audio(sample(1800))
                self.assertIs(s.turn_watch.followup[0], old)

    async def test_isolated_edge_noise_never_reaches_the_model(self):
        for onset in ([450], [1800]*4):
            self.make_session()
            old = await self.edge_case(onset, [0]*6)
            old.append_pcm.assert_not_called()
            self.assertIsNone(self.s.turn_watch.followup)

    async def test_pending_onset_dies_on_new_owner_or_manual_stop(self):
        for change in (lambda s:setattr(s, "wake_epoch", s.wake_epoch + 1),
                       lambda s:setattr(s, "turn", s.turn.copy()),
                       lambda s:setattr(s.commands, "probe", None),
                       lambda s:setattr(s, "closed", True)):
            self.make_session()
            old = await self.edge_case([1600]*2, change=change)
            old.append_pcm.assert_not_called()

    async def test_probe_covers_the_full_echo_shield_without_extending_bare_wake(self):
        from playback_commands import CommandProbe
        probe = CommandProbe(self.s, self.s.jobs["one"])
        timeouts = []
        async def timeout(waiter, timeout):
            waiter.close()
            timeouts.append(timeout)
            raise asyncio.TimeoutError()
        with patch("playback_commands.asyncio.wait_for", timeout):
            self.assertFalse(await probe.heard_followup())
            probe.interrupting = True
            self.assertFalse(await probe.heard_followup())
        self.assertEqual(timeouts, [.4, gw.ECHO_TAIL_SECONDS])

    async def test_bare_wake_during_playback_waits_for_a_question(self):
        self.result.return_value = dict(text='你好，樊总。')
        await self.feed()
        self.s.ws.send_json.assert_not_awaited()
        self.s.provider.append_pcm.assert_not_called()
        self.assertTrue(self.s.playback_active)

    async def test_provider_followup_watch_is_bound_to_undelivered_audio(self):
        self.result.return_value = dict(text='打断一下，示例馆有多少展项？')
        await self.feed(3000)
        s = self.s
        watch = s.turn_watch
        t = watch.since
        # A speaker can continue for much longer than an idle timeout.
        for i in range(120):
            s.provider.input_progress.return_value = (i,i,120-i)
            self.assertIsNone(watch.inspect(s, t+i))
        self.assertIsNone(watch.inspect(s,t+124.9))
        self.assertEqual(watch.inspect(s,t+125), 'followup_timeout')
        self.assertIsNone(watch.inspect(s,t+126))

    async def test_followup_wait_cannot_sleep_a_new_turn_or_replacement_provider(self):
        self.result.return_value = dict(text='打断一下，示例馆有多少展项？')
        for change in ('turn', 'provider', 'epoch'):
            self.make_session()
            await self.feed(3000)
            s = self.s
            watch = s.turn_watch
            if change == 'turn':
                s.turn = s.turn.copy()
            elif change == 'provider':
                s.provider = object()
            else:
                s.wake_epoch += 1
            self.assertIsNone(watch.inspect(s,watch.since+30))
            self.assertIsNone(watch.followup)

    async def paused_stop(self, change=None, *, enabled=True, title='审核过的主题',
                          incoming=(), dial_ok=True):
        self.make_session()
        s = self.s
        self.cfg.update(revision=17)
        s.turn.update(text='来宾说的话', revision=17)
        self.gateway.router = NS(m31=NS(exact_topic=Mock(return_value=title)))
        self.old = s.provider
        self.fresh = NS(append_pcm=Mock(), input_progress=Mock(return_value=(None, None, 0)))
        self.old.kiosk_replies = object()
        self.old.voiced_blocks = 0
        self.old.new_kiosk_connection = Mock(return_value=self.fresh)
        async def swap(old, fresh, valid):
            self.assertTrue(s.commands.holding_followup(s))
            self.assertTrue(valid())
            for level in incoming:
                await s.audio(sample(level))
            old.append_pcm.assert_not_called()
            fresh.append_pcm.assert_not_called()
            if change:
                change(s)
                self.assertFalse(valid())
                return False
            if not dial_ok:
                return False
            s.provider = fresh
            return True
        s.lifetime.replace_for_question = AsyncMock(side_effect=swap)
        with patch.dict(gw.os.environ, PEIZONG_RENEW_AFTER_STOP='1' if enabled else '0'), \
             patch('playback_commands.CommandProbe.heard_followup', return_value=False):
            await self.feed()

    async def test_explicit_stop_and_pause_renews_in_silence_without_replay(self):
        await self.paused_stop()
        self.assertIs(self.s.provider,self.fresh)
        self.assertEqual(self.s.lifetime.counts['stop_renewed'],1)
        self.old.new_kiosk_connection.assert_called_once_with(catalog_topic='审核过的主题')
        self.old.append_pcm.assert_not_called()
        self.fresh.append_pcm.assert_not_called()
        self.assertIsNone(self.s.turn_watch.followup)
        self.assertFalse(self.s.commands.holding_followup(self.s))

    async def test_speech_or_new_owner_during_dial_disqualifies_renewal(self):
        for change in (lambda s:setattr(s.provider,'voiced_blocks',1),
                       lambda s:setattr(s,'wake_epoch',s.wake_epoch+1),
                       lambda s:setattr(s,'closed',True),
                       lambda s:setattr(s,'turn',s.turn.copy()),
                       lambda s:s.gateway.settings.value.update(revision=18),
                       lambda s:setattr(s.gateway.router,'m31',object()),
                       lambda s:s.turn_watch.mark_stop(s,100.)):
            await self.paused_stop(change, incoming=(900,1700))
            self.assertIs(self.s.provider,self.old)
            self.fresh.append_pcm.assert_not_called()
            self.old.append_pcm.assert_not_called()

    async def test_speech_during_silent_renewal_reaches_only_winning_link(self):
        levels = (0,450,1800,0,2100)
        for adopted in (True,False):
            await self.paused_stop(incoming=levels, dial_ok=adopted)
            winner, other = (self.fresh,self.old) if adopted else (self.old,self.fresh)
            winner.append_pcm.assert_called_once_with(
                b''.join(sample(level) for level in levels),history=True)
            other.append_pcm.assert_not_called()
            self.assertIsNone(self.s.commands.probe)
            self.assertIsNone(self.s.turn_watch.followup)
        await self.paused_stop(incoming=(0,0,0))
        self.fresh.append_pcm.assert_not_called()
        self.old.append_pcm.assert_not_called()

    async def waiting_phrase(self, command, outcome):
        self.make_session()
        s = self.s
        s.gateway.settings.value.update(revision=12)
        s.turn.update(revision=12, text='旧问题')
        self.gateway.router = NS(m31=NS(exact_topic=Mock(return_value='示例馆的主要成果')))
        old = s.provider
        old.voiced_blocks = 0
        old.kiosk_replies = object()
        fresh = NS(append_pcm=Mock(), input_progress=Mock(return_value=(None,None,0)))
        old.new_kiosk_connection = Mock(return_value=fresh)
        async def dial(previous, candidate, valid):
            self.assertTrue(s.commands.holding_followup(s))
            self.assertTrue(valid())
            self.assertIs(previous, old)
            self.assertIs(candidate, fresh)
            # Packets arrive throughout the handshake.
            for v in (1900, 2200, 1700):
                await s.audio(sample(v))
            self.assertTrue(valid())
            old.append_pcm.assert_not_called()
            fresh.append_pcm.assert_not_called()
            if outcome=='reject':
                return False
            if outcome=='cancel':
                s.commands.probe=None
                self.assertFalse(valid())
                return False
            s.provider = fresh
            return True
        s.lifetime.replace_for_question=AsyncMock(side_effect=dial)
        async def recognized():
            for _ in range(7):
                await s.audio(sample(1700))
            return dict(text=command)
        self.result.side_effect = recognized
        with patch.dict(gw.os.environ, PEIZONG_RENEW_AFTER_STOP='1'):
            await self.feed(3000)
        s.lifetime.replace_for_question.assert_awaited_once()
        old.new_kiosk_connection.assert_called_once_with(catalog_topic='示例馆的主要成果')
        return old, fresh

    async def test_held_phrase_survives_dial_without_sending_any_part_twice(self):
        for command in ('打断一下。', '你好，樊总。'):
            for outcome in ('adopt', 'reject', 'cancel'):
                with self.subTest(command=command,outcome=outcome):
                    old,fresh = await self.waiting_phrase(command, outcome)
                    data=sample(0)+sample(1700)*7+sample(1900)+sample(2200)+sample(1700)
                    self.s.ws.send_json.assert_awaited_once_with(dict(type='interrupted',source='voice'))
                    if outcome=='cancel':
                        old.append_pcm.assert_not_called()
                        fresh.append_pcm.assert_not_called()
                        self.assertIsNone(self.s.turn_watch.followup)
                        continue
                    selected,idle = (fresh,old) if outcome=='adopt' else (old,fresh)
                    idle.append_pcm.assert_not_called()
                    selected.append_pcm.assert_called_once_with(data, history=True)
                    self.assertIs(self.s.turn_watch.followup[0], selected)

    async def test_partial_onset_uses_the_same_owner_as_audio_during_the_dial(self):
        s = self.s
        s.gateway.settings.value.update(revision=12)
        s.turn.update(revision=12,text='旧问题')
        self.gateway.router=NS(m31=NS(exact_topic=Mock(return_value='示例馆的主要成果')))
        fresh=NS(append_pcm=Mock(),input_progress=Mock(return_value=(None,None,0)))
        s.provider.voiced_blocks=0
        s.provider.new_kiosk_connection=Mock(return_value=fresh)
        async def dial(previous, candidate, valid):
            await s.audio(sample(1700))
            self.assertTrue(valid())
            s.provider=candidate
            return True
        s.lifetime.replace_for_question=AsyncMock(side_effect=dial)
        with patch.dict(gw.os.environ,PEIZONG_RENEW_AFTER_STOP='1'):
            old = await self.edge_case([450, 1800], [1600])
        old.append_pcm.assert_not_called()
        fresh.append_pcm.assert_called_once_with(
            sample(450)+sample(1800)+sample(1600)+sample(1700),history=True)
        self.assertEqual(s.lifetime.counts['held_renewed'],1)

    async def test_no_renewal_for_unmatched_context_or_disabled_feature(self):
        for enabled, title in [(True,None),(False,'已审核')]:
            await self.paused_stop(enabled=enabled,title=title)
            self.assertIs(self.s.provider,self.old)
            self.old.new_kiosk_connection.assert_not_called()

    async def test_post_stop_watch_covers_both_mic_paths_and_ignores_silence(self):
        for live in ('0','1'):
            self.make_session()
            s=self.s
            s.provider.kiosk_replies=object()
            before=s.lifetime.counts['post_stop_inputs']
            with patch.dict(gw.os.environ, XIAOLIN_SEED_LIVE=live):
                await s.interrupt(source='manual')
                s.last_playback_ended_at=0.
                for level in [0]*30+[350]*16+[2000]*11:
                    await s.audio(sample(level))
                self.assertIsNone(s.turn_watch.followup)
                await s.audio(sample(2000))
                self.assertIs(s.turn_watch.followup[0],s.provider)
                t=s.turn_watch.since
                self.assertIsNone(s.turn_watch.inspect(s,t+5.99))
                self.assertEqual(s.turn_watch.inspect(s,t+6.1),'followup_timeout')
                self.assertEqual(s.lifetime.counts["post_stop_inputs"]-before,1)
                if live=='1':
                    s.provider.append_pcm.assert_called()
                else:
                    s.provider.send.assert_awaited()

    async def test_late_input_counter_never_carries_over_to_next_wake_or_after_window(self):
        for change in ('wake','late','pause','new_turn'):
            self.make_session()
            s=self.s
            s.turn['cancelled']=True
            w=s.turn_watch
            w.mark_stop(s,10)
            w.after_stop_audio(s,10,32*220)
            if change=='wake':s.wake_epoch+=1
            if change=='new_turn':s.turn=dict(source='voice')
            w.after_stop_audio(s,23 if change=='late' else (10.6 if change=='pause' else 10.02),32*20)
            self.assertIsNone(w.followup)

    async def joint(self, heard, standalone=True, connected=True):
        self.make_session()
        self.gateway.router = NS(m31=NS(standalone_question=Mock(return_value=standalone)))
        self.old = self.s.provider
        self.fresh = NS(append_pcm=Mock(), input_progress=Mock(return_value=(1, 0, 0)))
        self.old.new_kiosk_connection = Mock(return_value=self.fresh)
        async def replace(old, fresh, valid):
            self.assertTrue(valid())
            if connected:
                self.s.provider = fresh
                return True
            return False
        self.s.lifetime.replace_for_question = AsyncMock(side_effect=replace)
        self.result.side_effect = [dict(text='打断一下，示例馆有多少展项？'), heard]
        frames = [3200] * 30 + [0] * 4 + [2900] * 60 + [0] * 21
        with patch.dict(gw.os.environ, PEIZONG_VERIFY_FOLLOWUP="1"):
            for v in frames:
                await self.s.audio(sample(v))
            await self.s.stop_cmd_task
        self.s.ws.send_json.assert_awaited_once_with(dict(type='interrupted', source='voice', followup=True))
        self.s.provider.append_pcm.assert_called_once()
        return b''.join(sample(v) for v in frames)

    async def test_only_independently_verified_suffix_is_sent_as_a_question(self):
        await self.joint(dict(text='示例馆有多少展项。'))
        self.assertEqual(self.s.lifetime.counts['verified_followups'], 1)
        self.assertIs(self.s.provider, self.fresh)
        self.old.append_pcm.assert_not_called()
        self.assertIs(self.s.turn_watch.followup[0], self.fresh)
        sent = self.s.provider.append_pcm.call_args
        self.assertEqual(sent.kwargs,dict(history=True))
        self.assertTrue(sent.args[0].endswith(sample(2900)*60+sample(0)*21))
        self.assertNotIn(sample(3200)*5,sent.args[0])
        with wave.open(io.BytesIO(self.http.post.call_args.kwargs['data'])) as w:
            self.assertEqual(w.readframes(w.getnframes()),sent.args[0])

    async def test_uncertain_word_or_unavailable_asr_preserves_all_samples(self):
        for result in (dict(text='大示例馆有多少展项？'), dict(text='有多少名党员？'), asyncio.TimeoutError()):
            expected = await self.joint(result)
            sent = self.s.provider.append_pcm.call_args
            self.assertEqual(sent.args[0],expected)
            self.assertEqual(sent.kwargs['command_prefixes'],('打断','打断一下'))
            self.assertNotIn('verified_followups',self.s.lifetime.counts)

    async def test_context_dependent_question_stays_intact_without_new_dial(self):
        expected = await self.joint(dict(text='示例馆有多少展项？'), standalone=False)
        self.assertIs(self.s.provider, self.old)
        self.old.new_kiosk_connection.assert_not_called()
        self.assertEqual(self.old.append_pcm.call_args.args[0], expected)
        self.assertEqual(self.http.post.call_count, 1)

    async def test_dial_unavailable_keeps_complete_input_on_original_link(self):
        expected = await self.joint(dict(text='示例馆有多少展项？'), connected=False)
        self.assertIs(self.s.provider, self.old)
        self.assertEqual(self.old.append_pcm.call_args.args[0], expected)
        self.fresh.append_pcm.assert_not_called()
