"""Late model traffic, failed ASR and long-running kiosk regression cases."""
import asyncio
import os
import unittest
from collections import Counter
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import gateway50 as gw
from seeduplex import ASR, SeedConnection
import turn_manager


class ProviderBoundaries(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        with patch.dict(os.environ, PEIZONG_PREVIEW='1'):
            self.p = SeedConnection()
        self.p._send = AsyncMock()

    def push(self, kind, **values):
        self.p.convert(dict(type=kind, **values))
        events = list(self.p.pending)
        self.p.pending.clear()
        return events

    async def test_late_cancel_ack_and_old_audio_do_not_close_new_reply(self):
        self.push('response.output_audio.started', response_id='first')
        await self.p.send('response.cancel', owner='first')
        self.assertFalse(self.push('response.output_audio.delta', delta='AAA='))
        self.push(ASR+'started', item_id='next')
        self.push(ASR+'completed', item_id='next', transcript='请继续')
        self.push('response.output_text.delta', response_id='second', delta='好')
        self.assertFalse(self.push('response.canceled'))
        self.assertFalse(self.push('response.output_audio.delta', delta='AAA='))
        for kind in ('response.output_audio.started', 'response.output_audio.delta',
                     'response.output_audio.done', 'response.done'):
            self.assertFalse(self.push(kind, response_id='first'))
        self.push('response.output_audio.started', response_id='second')
        await self.p.send('response.cancel', owner='first')
        self.p._send.assert_awaited_once_with('response.cancel')
        frames = self.push('response.output_audio.delta', delta='AAA=')
        self.assertEqual(frames[0]['response_id'], 'second')
        self.push('response.output_audio.done', response_id='second')
        self.assertFalse(self.push('response.output_audio.delta', delta='AAA='))
        self.assertEqual(self.push('response.done')[0]['response']['id'], 'second')
        self.assertFalse(self.push('response.done'))
        self.assertFalse(self.push('response.output_audio.started', response_id='second'))

    def test_echo_does_not_take_ownership_during_protected_playback(self):
        self.push("response.output_audio.started", response_id="answer")
        self.p.input_shielded = lambda: True
        self.assertFalse(self.push(ASR+"started", item_id="echo"))
        self.assertFalse(self.push(ASR+"failed", item_id="echo"))
        self.assertEqual(self.push("response.output_audio.delta", delta="AAAA")[0]["response_id"], "answer")

    async def test_tagged_first_delta_reopens_unlabelled_stream(self):
        self.push("response.output_audio.started", response_id="a")
        await self.p.send("response.cancel", owner="a")
        self.push(ASR+"started", item_id="followup")
        self.assertTrue(self.push("response.output_audio.delta", response_id="b", delta="AAAA"))
        self.assertTrue(self.push("response.output_audio.delta", delta="AAAA"))

    async def test_stalled_send_has_a_bound(self):
        self.p.SEND_TIMEOUT = .01
        self.p.ws = NS(send=lambda _: asyncio.Event().wait())
        with self.assertRaises(TimeoutError):
            await SeedConnection._send(self.p, "session.update")

    async def test_tool_completion_is_distinct_from_answer(self):
        events = self.push("response.function_call_arguments.done", response_id="tool",
                           items=[dict(name="coordinate_turn", call_id="c", arguments="{}")])
        self.assertEqual(events[-1]["response"]["id"], "tool")
        self.assertFalse(self.push("response.done", response_id="tool"))
        await self.p.send("conversation.item.create",
                          item=dict(type="function_call_output", call_id="c", output="{}"))
        await self.p.send("response.create")
        self.assertEqual(self.push("response.output_audio.started", response_id="answer")[0]
                         ["response"]["id"], "answer")
        self.assertFalse(self.push("response.done", response_id="tool"))
        self.assertEqual(self.push("response.output_audio.delta",delta="AAAA")[0]["response_id"],"answer")

    def test_asr_failure_bound_to_latest_item_and_new_speech_still_accepted(self):
        for item in ("before", "active"):
            self.push(ASR+'started', item_id=item)
        self.assertFalse(self.push(ASR+'failed', item_id="before"))
        self.assertEqual(self.p.item, "active")
        self.assertEqual(self.push(ASR+'failed', item_id="active"),
                         [dict(type="seed.asr_failed", item_id="active")])
        self.assertIsNone(self.p.item)
        self.assertFalse(self.push(ASR+'failed', item_id="active"))
        self.assertFalse(self.push(ASR+'started', item_id="active"))
        self.assertFalse(self.push("response.output_audio.started", response_id="stale"))
        self.push(ASR+'started', item_id="valid")
        self.assertEqual(len(self.push(ASR+'completed', item_id="valid", text="你好")), 2)
        self.assertTrue(self.push("response.output_audio.started", response_id="reply"))

    async def test_cancel_during_provider_close_does_not_run_double_readers(self):
        ready, release = asyncio.Event(), asyncio.Event()
        async def finish(_):
            ready.set()
            await release.wait()
            return dict(type="session.closed")
        ws = self.p.ws = NS(close=AsyncMock())
        self.p.append_pcm(bytes(640))
        self.p.transcript = "temporary"
        with patch('seeduplex.read_event', side_effect=finish) as receive:
            close = asyncio.create_task(self.p.close())
            await asyncio.wait_for(ready.wait(), .5)
            close.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await close
            release.set()
            await asyncio.wait_for(self.p.close(), .5)
            receive.assert_awaited_once()
        ws.close.assert_awaited_once()
        self.assertFalse(self.p.buffer)
        self.assertFalse(self.p.transcript)

    async def test_recent_ids_and_welcome_jobs_stay_bounded(self):
        blocked, jobs = turn_manager.RecentIds(), {}
        for i in range(10000):
            rid = str(i)
            blocked.add(rid)
            turn_manager.remember_job(jobs, dict(id=rid, turn=dict(welcome_only=True)))
        self.assertLessEqual(len(jobs), 128)
        self.assertEqual(len(blocked), 256)
        self.assertNotIn('0', blocked)
        self.assertIn('9999', jobs)
        self.assertIn('9999', blocked)


    def test_clean_connection_only_copies_static_kiosk_settings(self):
        self.p.rid='old'
        self.p.transcript='previous'
        self.p.config['instructions']='only the studio'
        self.p.input_shielded = Mock()
        with patch.dict(os.environ, PEIZONG_PREVIEW='1'):
            fresh = self.p.new_kiosk_connection()
        self.assertEqual(fresh.config, self.p.config)
        self.assertIs(fresh.input_shielded, self.p.input_shielded)
        self.assertIsNone(fresh.rid)
        self.assertFalse(fresh.transcript)
        self.assertIsNotNone(fresh.kiosk_replies)
        self.p.duplex=True
        self.assertIsNone(self.p.new_kiosk_connection())
        self.p.duplex=False
        self.p.config['tools']=[{}]
        self.assertIsNone(self.p.new_kiosk_connection())

    def test_new_connection_preserves_only_one_interrupted_catalog_title(self):
        self.p.transcript='not public'
        base = self.p.config['instructions']
        with patch.dict(os.environ, PEIZONG_PREVIEW='1'):
            first = self.p.new_kiosk_connection(catalog_topic='上一话题')
            second = first.new_kiosk_connection(catalog_topic='另一话题')
            standalone = second.new_kiosk_connection()
        self.assertEqual(first.config['audio'], self.p.config['audio'])
        self.assertTrue(first.config['instructions'].startswith(base+'\n'))
        self.assertIn('另一话题', second.config['instructions'])
        self.assertNotIn('上一话题', second.config['instructions'])
        self.assertNotIn(self.p.transcript, first.config['instructions'])
        self.assertEqual(standalone.config['instructions'], base)

    def test_quiet_onset_invalidates_renewal_but_silence_does_not(self):
        self.p.append_pcm(bytes(640))
        self.assertEqual(self.p.voiced_blocks, 0)
        self.p.append_pcm(bytes([1, 0]) * 320)
        self.assertEqual(self.p.voiced_blocks, 1)
        self.assertIsNone(self.p.input_progress()[0])

    def replay(self):
        self.p.append_pcm(b'\x00\x08' * 16000, history=True, command_prefixes=('打断','打断一下'))
        self.assertFalse(self.push(ASR+'started',item_id='prefix',_frame_at=17.))

    def test_replayed_prefix_only_does_not_stop_a_second_time(self):
        self.replay()
        self.assertFalse(self.push(ASR+'completed',item_id='prefix',text='打断。'))
        self.assertFalse(self.push('response.output_audio.started', response_id='stale'))
        self.assertFalse(self.push(ASR+'completed',item_id='prefix',text='打断。'))
        self.assertIsNone(self.p.item)
        self.assertEqual(self.push(ASR+'started',item_id='question')[0]['item_id'], 'question')
        self.assertEqual(self.push(ASR+'completed', item_id='question', text='团队多少人？')[-1]['transcript'],
                         '团队多少人？')
        self.assertTrue(self.push('response.output_audio.started',response_id='answer'))
        self.assertIsNone(self.p.command_replay)
        self.assertTrue(self.push(ASR+'started',item_id='next'))
        self.assertEqual(self.push(ASR+'completed',item_id='next',text='打断。')[-1]['transcript'], '打断。')

    def test_unbroken_request_and_distinct_commands_are_not_filtered(self):
        for phrase in ('打断一下，团队多少人？', '停止回复。', '打断一下', '打断这句话。'):
            self.setUp()
            self.replay()
            if phrase == '打断一下':
                # No pending audio of this replay, even with newer mic audio queued.
                self.p.command_replay.remaining=0
                self.p.append_pcm(b'\x00\x08' * 640)
            events=self.push(ASR+'completed',item_id='prefix',text=phrase)
            self.assertEqual([e['type'] for e in events],['input_audio_buffer.speech_started',
                             'input_audio_buffer.speech_stopped', ASR+'completed'])
            self.assertEqual(events[0]['_frame_at'],17.)
            self.assertEqual(events[-1]['transcript'],phrase)

    async def test_replay_failure_and_clear_do_not_mute_the_next_turn(self):
        self.replay()
        self.assertEqual([e['type'] for e in self.push(ASR+'failed',item_id='prefix')],
                         ['input_audio_buffer.speech_started','seed.asr_failed'])
        self.assertIsNone(self.p.command_replay)
        self.p.append_pcm(b'\x00\x08' * 100, history=True, command_prefixes=('暂停',))
        await self.p.send('input_audio_buffer.clear')
        self.assertIsNone(self.p.command_replay)
        self.assertTrue(self.push(ASR+'started',item_id='another'))

    def test_early_model_output_releases_deferred_start(self):
        self.replay()
        self.assertEqual([e['type'] for e in self.push('response.output_audio.started',response_id='early')],
                         ['input_audio_buffer.speech_started', 'response.created'])
        self.assertIsNone(self.p.command_replay)


class DialogueLiveness(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.s = NS(awake=True, provider=object(), turn=dict(id="a"), jobs={},
                    p=NS(asr=NS(queue=asyncio.Queue())), response=None, idle=asyncio.Event(),
                    user_speaking=True, last_voice_at=None)
        self.watch = turn_manager.TurnWatch()

    def test_long_speech_and_long_playback_are_not_fixed_deadlines(self):
        for t in range(600):
            self.s.last_voice_at = t
            self.assertIsNone(self.watch.inspect(self.s,t))
        self.assertEqual(self.watch.inspect(self.s,620), "input_timeout")
        self.s.user_speaking=False
        self.assertIsNone(self.watch.inspect(self.s,621))
        self.assertEqual(self.watch.inspect(self.s,642), "reply_timeout")
        self.s.jobs['r'] = job = dict(id="r", audio_bytes=5000)
        self.s.response='r'
        for t in range(643,1000):
            job['exact_played_ms']=t
            self.assertIsNone(self.watch.inspect(self.s,t))
        self.assertEqual(self.watch.inspect(self.s,1020), "playback_timeout")
        self.s.turn["completed"]=True
        self.s.idle.set()
        self.assertIsNone(self.watch.inspect(self.s,1042))

    async def test_failed_asr_releases_only_selected_turn(self):
        gateway = NS(settings=NS(value={"model":gw.SEED_MODEL,"avatar_id":"peizong","revision":1}),
                     dlog=Mock(), lifecycle_counts=Counter())
        s = gw.Session(gateway, NS(closed=False, send_json=AsyncMock()), "visitor")
        s.user_speaking = s.awake = True
        s.p = NS(flush_talk=Mock())
        s.turn = dict(id="current",source="voice")
        s.inputs = {"i":s.turn, "old":dict(id="old",source="voice")}
        s.provider = NS(receive=AsyncMock(side_effect=[
            dict(type="seed.asr_failed",item_id=item) for item in ["old","i","i"]
        ]+[asyncio.CancelledError()]))
        await s.receive_provider()
        self.assertFalse(s.user_speaking)
        self.assertTrue(s.awake)
        self.assertTrue(s.idle.is_set())
        self.assertEqual(gateway.lifecycle_counts['asr_failed'],1)
        s.ws.send_json.assert_awaited_once_with(dict(type="transcription_failed",item_id="i"))
        s.p.flush_talk.assert_called_once()
