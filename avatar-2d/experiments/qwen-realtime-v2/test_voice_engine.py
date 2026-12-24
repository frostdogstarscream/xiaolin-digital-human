"""Voice contracts without the 50 fps gateway, ASR services, devices or GPU."""

import asyncio
import audioop
import base64
from collections import Counter
import random
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock

from adaptive_endpoint import ContinuationGuard
from turn_manager import recover_tail, streaming_pause, unfinished_clause
from voice_engine import VoiceInteraction, VoicePolicy
from voice_input import InputWindow, PcmPacer, enqueue_pcm, finish_pcm, pcm_packets
from voice_policy import capture_policy, command_policy


class PacketTests(TestCase):
    def test_cadence_catchup_and_stall_never_burst_or_drop(self):
        clock = PcmPacer()
        self.assertEqual(clock.deadline(1.0, 1.0, 2560, catch_up=True), 1.020)
        self.assertEqual(clock.deadline(1.0, 1.0, 2562, catch_up=True), 1.012)
        self.assertEqual(clock.deadline(1.0, 1.0, 5000, catch_up=False), 1.020)
        self.assertEqual(clock.deadline(1.0, 2.0, 5000, catch_up=True), 2.0)
        raw = bytes(range(256)) * 19
        queue = bytearray(raw)
        blocks = []
        while queue:
            blocks.append(clock.take(queue))
        self.assertEqual(b"".join(blocks), raw)
        self.assertEqual(clock.pad(blocks[-1]), raw[-384:] + bytes(256))
        self.assertEqual(clock.pad(clock.take(queue)), bytes(640))
        self.assertEqual(b"".join(pcm_packets(raw)), raw)

    def test_every_sample_survives_rounding_and_fragmented_provider_pcm(self):
        rng = random.Random(20261224)
        for samples in (1, 2, 479, 480, 481, 960, 9600, 10921):
            with self.subTest(samples=samples):
                raw = rng.randbytes(2 * samples)
                expected = audioop.ratecv(raw, 2, 1, 24000, 16000, None)[0]
                job = dict(pending=b"", rate_state=None, audio_bytes=len(raw))
                frames = []

                def enqueue(owner, data, end=False):
                    self.assertIs(owner, job)
                    self.assertTrue(data)
                    self.assertTrue(end or len(data) % 640 == 0)
                    frames.append((data, end))

                index = 0
                while index < len(raw):
                    size = rng.randint(1, 980) * 2
                    enqueue_pcm(job, raw[index : index + size], enqueue)
                    index += size
                finish_pcm(job, enqueue)
                finish_pcm(job, enqueue)
                self.assertEqual(b"".join(data for data, _ in frames), expected)
                self.assertEqual([end for _, end in frames], [False] * (len(frames) - 1) + [True])

    def test_cancelled_or_empty_pcm_has_no_terminal_frame(self):
        for job in [dict(audio_bytes=0), dict(cancelled=True, audio_bytes=2, pending=b"\x00\x00")]:
            finish_pcm(job, lambda *a, **kw: self.fail("retired audio was queued"))

    def test_policy_has_no_cross_role_fallback(self):
        policy = capture_policy({"avatar_id": "peizong"}, True, ("peizong",), False, {})
        other = capture_policy({"avatar_id": "unrelated"}, True, ("unrelated",), False, {})
        self.assertEqual((policy.guarded_commands, policy.packet_ms), (True, 20))
        self.assertEqual(other, VoicePolicy())
        self.assertFalse(policy.streaming_pause_guard)
        self.assertTrue(capture_policy({"avatar_id":"peizong"}, True, (), False,
                                       {"PEIZONG_STREAMING_PAUSE_GUARD":"1"}).streaming_pause_guard)
        self.assertFalse(capture_policy({"avatar_id":"peizong"}, True, (), False,
                                        {"PEIZONG_STREAMING_PAUSE_GUARD":"0"}).streaming_pause_guard)
        self.assertFalse(command_policy(True, "unrelated", {}).use_catalog)
        self.assertFalse(command_policy(True, "peizong", {"PEIZONG_DIRECT_QUESTIONS": "0"}).direct_questions)
        with self.assertRaises(ValueError):
            VoicePolicy(barge_ms=501)
        with self.assertRaises(ValueError):
            VoicePolicy(packet_ms=0)


class Harness(VoiceInteraction):
    """Minimal owner with a synthetic identity and no business or media stack."""

    def __init__(self, **settings):
        self.voice_settings = settings
        super().__init__(settings, VoicePolicy(guarded_commands=True))
        self.closed = self.validation = False
        self.awake = self.wake_listening = True
        self.response = self.turn = self.endpoint = None
        self.jobs = {}
        self.provider = NS(send=AsyncMock(), append_pcm=Mock())
        self.idle = asyncio.Event()
        self.idle.set()
        self.lifetime = NS(counts=Counter())
        self.clear_local = Mock()
        self.emit = AsyncMock()
        self.cancel_auxiliary = AsyncMock()
        self._finish_interrupt_upstream = AsyncMock()
        self.background_task = asyncio.create_task
        self.enqueue = Mock()
        self.queued_playback = self.duplex_active = self.native_input = lambda: False
        self.auxiliary_active = self.auxiliary_running = self.can_track_followup = lambda: False

    async def send_voice_input(self, provider, pcm, **options):
        await provider.send(pcm, **options)


class InteractionTests(IsolatedAsyncioTestCase):
    async def test_streaming_guard_delays_only_unfinished_probes(self):
        for text in ('示例馆有多少展项', '这个多少钱', '示例馆是哪一年成立的', '门票价格是多少？',
                     '你能听到我说话吗？', '现在几点', '示例馆在哪里', '请问有几个人'):
            self.assertEqual(streaming_pause(text), 'normal', text)
        self.assertEqual(streaming_pause(''), 'fallback')
        for text in ('项目是哪一年？', '示例馆是在哪年', '团队有多少名', '你能听到我说',
                     '你能听到我', '请帮我把', '大厅有几座'):
            async def lookup(_):
                return streaming_pause(text)
            guard = ContinuationGuard(lookup)
            voice = b'\x00\x08' * 1600
            for _ in range(5):
                self.assertEqual(guard.feed(voice, True), voice)
            quiet = bytearray()
            for _ in range(50):
                quiet.extend(guard.feed(bytes(640), True))
                await asyncio.sleep(0)
            self.assertEqual(len(quiet), 140*32, text)
            self.assertEqual(guard.feed(voice, True), bytes(80*32)+voice)
            self.assertEqual(guard.resume_count, 1)
            guard.reset()

    async def test_pause_extension_requires_syntax_and_continuation(self):
        for text in ('请问', '我们想了解一下关于', '参观团有多少名', '请帮我把', '请问现在能听到我',
                     '示例馆是哪一年？', '你能听到我说'):
            self.assertTrue(unfinished_clause(text), text)
        for text in ('请介绍一下展厅的主要成果。', '示例馆是哪一年成立的？', '我说的话能听到吗？', '示例馆有多少展项？'):
            self.assertFalse(unfinished_clause(text), text)
        for reset in (False, True):
            w = InputWindow()
            w.feed(b'\0\x08'*3200 + bytes(800*32), 10.)
            pending = asyncio.create_task(w.wait_for_continuation(10.8))
            await asyncio.sleep(0)
            w.feed(b'\0\x08'*320, 10.9)
            self.assertFalse(pending.done())
            if reset:
                w.clear()
            w.feed(b'\0\x08'*320, 10.92)
            self.assertEqual(await pending, not reset)
        self.assertFalse(await w.wait_for_continuation(14.))

    async def test_complete_question_does_not_wait_for_silence(self):
        s = Harness(revision=1)
        s.turn = {}
        s.inputs = {"q": s.turn}
        w = InputWindow()
        w.feed(b'\0\x08'*3200, 10.)
        w.wait_for_continuation = AsyncMock()
        s.provider = NS(input_window=w,duplex=False,input_progress=lambda:(0,0,0),
                        pending=[dict(type="conversation.item.input_audio_transcription.completed",
                                      item_id="q",transcript="这个产品能订购吗？")])
        self.assertFalse(await recover_tail(s,s.provider,s.turn,10.8))
        w.wait_for_continuation.assert_not_awaited()

    async def test_old_interrupt_notification_never_cancels_new_owner(self):
        for change in ("provider", "wake", "turn", "closed"):
            with self.subTest(change=change):
                s = Harness()

                async def replace(*args, **kwargs):
                    if change == "provider":
                        s.provider = NS()
                    elif change == "wake":
                        s.wake_epoch += 1
                    elif change == "turn":
                        s.turn = {}
                    else:
                        s.closed = True

                s.emit.side_effect = replace
                await s.interrupt("voice")
                await asyncio.sleep(0)
                s._finish_interrupt_upstream.assert_not_called()

    async def test_silence_does_not_replace_an_in_progress_quiet_syllable(self):
        s = Harness()
        weak = b"\x04\x00" * 320
        await s.audio(weak)
        s.user_speaking = True
        await s.audio(weak)
        self.assertEqual([c.args[0] for c in s.provider.send.await_args_list], [bytes(640), weak])
        for bad in (b"", b"x", bytes(32002)):
            with self.assertRaises(RuntimeError):
                await s.audio(bad)
        s.closed = True
        await s.audio(weak)
        self.assertEqual(s.provider.send.await_count, 2)

    async def test_interruption_preroll_is_contiguous_and_bound_to_one_provider(self):
        for replace in (False, True):
            s = Harness(barge_in_enabled=True)
            s.playback_active = True
            old = s.provider
            fresh = NS(send=AsyncMock())

            async def stop(**kw):
                if replace:
                    s.provider = fresh

            s.interrupt = AsyncMock(side_effect=stop)
            blocks = [bytes([i, 32]) * 320 for i in range(20)]
            for block in blocks[:-1]:
                await s.audio(block)
            s.interrupt.assert_not_awaited()
            await s.audio(blocks[-1])
            s.interrupt.assert_awaited_once_with(source="voice")
            self.assertEqual(
                b"".join(c.args[0] for c in old.send.await_args_list), b"" if replace else b"".join(blocks)
            )
            fresh.send.assert_not_awaited()

    async def test_new_arrivals_never_overtake_wake_audio_or_cross_provider(self):
        for replace in (False, True):
            s = Harness()
            old = s.provider
            fresh = NS(send=AsyncMock())
            head, tail, late = [bytes([i, 20]) * 640 for i in range(3)]

            async def arriving(pcm):
                if pcm == head:
                    s.wake_pending.append(late)
                    if replace:
                        s.provider = fresh

            old.send.side_effect = arriving
            s.wake_pending.append(head + tail)
            await s._drain_wake_audio(s.wake_epoch)
            self.assertEqual(
                [c.args[0] for c in old.send.await_args_list], [head] if replace else [head, tail, late]
            )
            fresh.send.assert_not_awaited()

    async def test_idle_requires_quiet_and_a_current_visit(self):
        s = Harness()
        self.assertTrue(s.should_sleep(50, 40))
        s.turn_watch.heard(s, 49.9)
        self.assertFalse(s.should_sleep(50, 40))
        s.wake_epoch += 1
        self.assertTrue(s.should_sleep(50, 40))
        s.collecting_wake = True
        self.assertFalse(s.should_sleep(50, 40))
        self.assertFalse(s.should_sleep(999, 0))

    async def test_stale_asr_check_cannot_clear_reused_window(self):
        s = Harness(revision=1)
        s.turn = {}
        s.inputs = {"own": s.turn}
        window = InputWindow()
        window.feed(b"\x00\x08" * 3200 + bytes(800 * 32) + b"\x00\x08" * 3200, 1.0)
        s.provider = NS(
            input_window=window,
            duplex=False,
            input_progress=lambda: (0, 0, 0),
            pending=[
                dict(
                    type="conversation.item.input_audio_transcription.completed",
                    item_id="own",
                    transcript="旧问题",
                )
            ],
        )
        next_pcm = b"\0\x06" * 3200

        async def check(_pcm):
            window.clear()
            window.feed(next_pcm, 3.0)
            return "旧问题的后半句"

        s.recognize_tail = check
        self.assertFalse(await recover_tail(s, s.provider, s.turn, 2.0))
        self.assertEqual(window.joined(), next_pcm)

    async def test_interleaved_visitors_have_distinct_state_even_with_identical_ids(self):
        first, second = Harness(), Harness()
        first.wake_pending.append(bytes(640))
        first.turn_watch.heard(first, 4.0)
        first.barge_in_preroll.append(bytes(640))
        first.commands.probe = object()
        self.assertFalse(second.wake_pending.data)
        self.assertFalse(second.barge_in_preroll.data)
        self.assertFalse(second.turn_watch.starting(second, 4.1))
        self.assertIsNone(second.commands.probe)

    async def test_cancelled_audio_deltas_do_not_reach_render_or_ui(self):
        s = Harness()
        await s._provider_audio({"cancelled": True}, {"delta": base64.b64encode(bytes(960))})
        s.enqueue.assert_not_called()
        s.emit.assert_not_awaited()
