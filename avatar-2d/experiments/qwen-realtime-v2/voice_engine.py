"""Per-session voice interaction for a realtime avatar.

The gateway supplies the model and renderer operations. This base owns the
mic, wake generation, playback interruption and PCM delivery. It never opens
a provider, chooses a voice, reads deployment switches or looks up a role.
Keep calls on the owning event loop. Every await can retire an input owner.
"""

import asyncio
from log_writer import turn_writer
import audioop
import base64
import time
from dataclasses import dataclass

import aiohttp

from human_turn_helpers import split_interrupted_text
from playback_commands import ECHO_TAIL_SECONDS, PlaybackCommands
from turn_manager import TurnWatch
from voice_input import enqueue_pcm, finish_pcm, pcm_packets, wake_preroll
from wake_gate import (
    PcmTail,
    PlaybackCommandBuffer,
    TIMEOUT_SECONDS,
    WakeBuffer,
    db_from_rms,
    primary_wake_word,
    wake_question,
)

MAX_AUDIO_BYTES = 48000 * 95
MAX_QUEUE_FRAMES = 4500
DEFAULT_VAD_MS = 600


@dataclass(frozen=True)
class VoicePolicy:
    """Capabilities set by deployment. Capture format is 16 kHz mono PCM16."""

    guarded_commands: bool = False
    streaming_pause_guard: bool = False
    packet_ms: int = 40
    early_wake: bool = False
    probe_duplex_stop: bool = False
    barge_ms: int = 400
    pre_roll_ms: int = 500
    wake_pending_ms: int = 5000

    def __post_init__(self):
        if self.packet_ms not in (20, 40, 100):
            raise ValueError("Unsupported microphone packet duration")
        if not 0 < self.barge_ms <= self.pre_roll_ms <= 5000:
            raise ValueError("Invalid interruption buffer")
        if not 0 < self.wake_pending_ms <= 12000:
            raise ValueError("Invalid wake buffer")


class VoiceInteraction:
    """One instance per control connection, never shared between visitors."""

    def __init__(self, cfg, policy):
        self.voice_policy = policy
        self.mic_bytes = self.wake_checks = self.wake_detections = 0
        self.last_input_at = self.last_voice_at = None
        self.wake_buffer = WakeBuffer(
            cfg.get('wake_silence_ms', 900), cfg.get('vad_threshold', 0.65), cfg.get('listen_db_threshold', -40)
        )
        self.wake_listening = self.awake = self.collecting_wake = False
        self.wake_epoch = 0
        self.wake_task = self._probe_parts = self._probe_task = None
        self.wake_activity = 0.0
        self._wake_replayed = False
        self.wake_timing = {}
        self.wake_pending = PcmTail(policy.wake_pending_ms)
        self.commands = PlaybackCommands(policy.guarded_commands)
        buffer_type = PlaybackCommandBuffer if self.commands.guarded else WakeBuffer
        self.stop_cmd_buffer = buffer_type(
            420, cfg.get('vad_threshold', 0.65), cfg.get('listen_db_threshold', -40)
        )
        self.stop_cmd_task = None
        self.turn_watch = TurnWatch()
        self.playback_active = self.user_speaking = False
        self.last_playback_ended_at = self.barge_in_streak_ms = 0.0
        self.barge_in_preroll = PcmTail(policy.pre_roll_ms)
        self.last_interrupted = None
        self.cancel_guard_until = 0.0

    def configure_voice_buffers(self, cfg):
        thresholds = cfg.get('vad_threshold', 0.65), cfg.get('listen_db_threshold', -40)
        self.wake_buffer.configure(cfg.get('wake_silence_ms', 900), *thresholds)
        self.stop_cmd_buffer.configure(420, *thresholds)

    def current_wake_word(self):
        return primary_wake_word(self.current_wake_spec())

    def _is_speaking_window(self):
        # Some adapters enqueue audio before actual speaker playout.
        return (
            self.playback_active
            or self.queued_playback()
            or time.monotonic() - self.last_playback_ended_at < ECHO_TAIL_SECONDS
        )

    def is_playback_shielded(self):
        return (
            not self.duplex_active()
            and not self.voice_settings.get('barge_in_enabled', False)
            and self._is_speaking_window()
        )

    def should_sleep(self, now, idle_limit):
        return (
            idle_limit > 0
            and self.wake_listening
            and self.awake
            and not self.user_speaking
            and not self.playback_active
            and self.idle.is_set()
            and now - self.wake_activity >= idle_limit
            and not self.collecting_wake
            and not self.commands.holding_followup(self)
            and not self.turn_watch.starting(self, now)
        )

    def _reset_barge(self):
        self.barge_in_streak_ms = 0.0
        self.barge_in_preroll.clear()

    async def _auto_sleep_after_farewell(self, turn):
        await asyncio.sleep(0.6)
        if (
            not self.closed
            and self.turn is turn
            and self.wake_listening
            and self.awake
            and not self.user_speaking
            and not self.playback_active
            and not self.turn_watch.starting(self, time.monotonic())
        ):
            await self.sleep_voice()

    def _record_interrupted_turn(self, previous):
        if not previous or previous.get('completed') or previous.get('welcome_only'):
            return (None, 0, '')
        job = self.jobs.get(self.response) if self.response else None
        if not job or job.get('turn') is not previous:
            for cand in reversed(list(self.jobs.values())):
                if cand.get('turn') is previous:
                    job = cand
                    break
        if not job:
            return (None, 0, '')
        played_ms = (
            max(0, round(job.get('exact_played_ms', job.get('last_progress_ms', 0.0))))
            if 'first_play_at' in job
            else 0
        )
        total_ms = max(played_ms, round(job.get('enqueued_ms', 0.0)), round(job.get('audio_bytes', 0) / 48.0))
        spoken, unspoken = split_interrupted_text(job.get('text', ''), played_ms, total_ms)
        if spoken or unspoken:
            self.last_interrupted = dict(
                spoken=spoken, unspoken=unspoken, played_ms=played_ms, at=time.monotonic()
            )
        return (job.get('item_id'), played_ms, spoken)

    def upstream_position(self, item_id, played_ms):
        for job in reversed(self.jobs.values()):
            if job.get('item_id') == item_id:
                return int(played_ms) + job.get('trim_ms', 0)
        return int(played_ms)

    async def interrupt(self, source='manual', *, followup=False):
        if getattr(self, 'endpoint', None):
            self.endpoint.reset()
        previous = self.turn
        provider = self.provider
        epoch = self.wake_epoch
        was_running = bool(
            previous
            and not previous.get('completed')
            and not previous.get('cancelled')
            and not previous.get('welcome_only')
        )
        item_id, played_ms, spoken = self._record_interrupted_turn(previous)
        had_active = bool(
            self.provider
            and not self.idle.is_set()
            and self.response is not None
            and not (previous and previous.get('welcome_only'))
        )
        auxiliary_running = self.auxiliary_running()
        # A long reply can outlast the idle interval. Give a visitor who
        # interrupted it the same listening window as after normal playback.
        if source in ('manual', 'voice') and self.awake:
            self.wake_activity = time.monotonic()
            if getattr(self.provider, 'input_window', None):
                self.provider.input_window.clear()
            if self.commands.guarded and self.can_track_followup():
                self.turn_watch.mark_stop(self, self.wake_activity)
        if source == 'manual':
            self.wake_pending.clear()
            self.commands.probe = None
            self.turn_watch.followup = None
        if source == 'new_input' and not was_running and not had_active and not auxiliary_running:
            self.cancel_guard_until = 0.0
            self.idle.set()
            self.clear_local()
            return
        if self.provider and (not self.idle.is_set() or self.response is None) and source != 'new_input':
            self.cancel_guard_until = time.monotonic() + 2.5
        elif source == 'new_input':
            self.cancel_guard_until = 0.0
        if not had_active:
            self.idle.set()
        self.clear_local()
        if was_running:
            status = {'voice': 'interrupted_voice', 'new_input': 'superseded'}.get(source, 'interrupted_manual')
            reason = (
                '语音插话打断'
                if source == 'voice'
                else ('新问题打断' if source == 'new_input' else '手动点击打断')
            )
            detail = dict(interrupted_reason=reason)
            if played_ms > 0:
                detail['played_ms'] = played_ms
            kw = dict(status=status, detail=detail)
            if spoken:
                kw['assistant_text'] = spoken + f' [播至{played_ms/1000:.1f}s打断]'
            turn_writer(self.dlog, previous).update_turn(previous['id'], **kw)
        await self.cancel_auxiliary()
        if (
            epoch != self.wake_epoch
            or provider is not self.provider
            or self.closed
            or self.turn is not previous
        ):
            return
        if source == 'new_input':
            await self._finish_interrupt_upstream(previous, provider, had_active, item_id, played_ms)
            if (
                not self.closed
                and epoch == self.wake_epoch
                and self.turn is previous
                and provider is self.provider
            ):
                await self.emit('interrupted', source=source)
        else:
            await self.emit('interrupted', source=source, **({'followup': True} if followup else {}))
            # Never cancel a replacement socket after a delayed WS notification.
            if (
                not self.closed
                and provider is self.provider
                and epoch == self.wake_epoch
                and self.turn is previous
            ):
                self.background_task(
                    self._finish_interrupt_upstream(previous, provider, had_active, item_id, played_ms)
                )

    async def probe_wake(self, parts, epoch, spec):
        # Local only. The normal end-of-utterance path owns a reset buffer.
        prefix = b''.join(parts)
        check_at = time.monotonic()
        try:
            recognized = await self.recognize_wake(prefix, 0.85)
        except (asyncio.TimeoutError, aiohttp.ClientError, ValueError):
            return
        question = wake_question(recognized.get('text', ''), spec)
        if (
            question is None
            or self.closed
            or epoch != self.wake_epoch
            or not self.wake_listening
            or self.awake
            or self.collecting_wake
            or not self.native_input()
            or self.current_wake_spec() != spec
            or self.wake_buffer.parts is not parts
        ):
            return
        pcm = b''.join(parts)
        self._probe_parts = None
        self.wake_buffer.reset()
        self.wake_pending.clear()
        # No timestamp alignment is available from the local ASR. Only remove
        # a confirmed standalone keyword, keeping overlap for the next onset.
        if not question:
            self.wake_pending.append(pcm[max(0, len(prefix) - 3200) :])
            pcm = prefix
        self.collecting_wake = True
        self.wake_task = asyncio.current_task()
        await self.detect_wake(pcm, epoch, early=(recognized, check_at))

    async def audio(self, raw):
        if not raw or len(raw) % 2 or len(raw) > 32000:
            raise RuntimeError('Invalid microphone PCM')
        if self.closed:
            return
        self.mic_bytes += len(raw)
        rms = audioop.rms(raw, 2)
        if getattr(self.provider, 'clock', None):
            c = self.provider.clock
            c.marks['gateway_rx'] = c.now()
            if rms > 328:
                c.marks['gateway_voice'] = c.now()
        cfg = self.voice_settings
        db = db_from_rms(rms)
        if db >= cfg.get('listen_db_threshold', -40):
            if self.user_speaking:
                self.last_voice_at = time.monotonic()
            elif (
                self.awake and self.wake_listening and self.commands.guarded and not self._is_speaking_window()
            ):
                self.turn_watch.heard(self, time.monotonic())
        if self.collecting_wake or (self.awake and self.turn and self.turn.get('welcome_only')):
            if await self._during_wake(raw, db, cfg):
                return
        if self.wake_listening and not self.awake:
            self._listen_for_keyword(raw, db, cfg)
            return
        if self.awake and self.duplex_active():
            self.provider.append_pcm(raw)
            if self.voice_policy.probe_duplex_stop:
                self.probe_duplex_command(raw)
            if self.provider.endpoint:
                self.provider.endpoint.feed(raw)
            return
        if self.awake and (self._is_speaking_window() or self.commands.holding_followup(self)):
            await self._during_playback(raw, rms, db, cfg)
            return
        await self._live_audio(raw, db, cfg)

    async def _during_wake(self, raw, db, cfg):
        """Return True when this packet is buffered, dropped or already drained."""
        job = self.jobs.get(self.response)
        started = bool(
            self.awake
            and job
            and job['turn'] is self.turn
            and job.get('first_play_at')
            and not job.get('cancelled')
        )
        # The cached greeting can finish before the model connects. Resume
        # buffering after its echo tail until _drain_wake_audio takes over.
        after_greeting = (
            started
            and self.collecting_wake
            and job['turn'].get('welcome_only')
            and job.get('ended_at')
            and not self._is_speaking_window()
        )
        collecting = self.collecting_wake
        if not started or after_greeting:
            if self.collecting_wake:
                if (self.native_input() or self.commands.guarded) and len(raw) + len(
                    self.wake_pending.data
                ) > self.wake_pending.limit:
                    await self.sleep_voice()
                    await self.emit('error', message='连接等待过长，请重新唤醒并提问。')
                    return True
                self.wake_pending.append(raw)
            if (
                not started
                and self.awake
                and self.turn
                and self.turn.get('welcome_only')
                and not self.turn.get('cancelled')
                and not self.turn.get('completed')
                and db >= cfg.get('listen_db_threshold', -40)
            ):
                epoch = self.wake_epoch
                await self.interrupt(source='new_input')
                if self.closed or epoch != self.wake_epoch:
                    return True
                self.last_playback_ended_at = 0.0
            if collecting:
                return True
        return False

    def _listen_for_keyword(self, raw, db, cfg):
        if self.wake_task and not self.wake_task.done():
            return
        feed_raw = raw if db >= cfg.get('listen_db_threshold', -40) else bytes(len(raw))
        pcm = self.wake_buffer.feed(feed_raw)
        if (
            not pcm
            and self.native_input()
            and self.voice_policy.early_wake
            and self.wake_buffer.seconds >= 1.36
            and self.wake_buffer.speech >= 0.4
            and getattr(self, '_probe_parts', None) is not self.wake_buffer.parts
        ):
            self._probe_parts = self.wake_buffer.parts
            self._probe_task = self.background_task(
                self.probe_wake(self.wake_buffer.parts, self.wake_epoch, self.current_wake_spec())
            )
        if pcm:
            self._probe_parts = None
            self.wake_pending.clear()
            self.collecting_wake = True
            self.wake_task = self.background_task(self.detect_wake(pcm, self.wake_epoch))
        return

    async def _live_audio(self, raw, db, cfg):
        self._reset_barge()
        self.stop_cmd_buffer.reset()
        if self.auxiliary_active():
            await self.feed_auxiliary(raw)
            return
        if not self.provider:
            if self.wake_listening:
                return
            raise RuntimeError('请先开启唤醒监听')
        if db < cfg.get('listen_db_threshold', -40) and not self.user_speaking:
            raw = bytes(len(raw))
        if getattr(self, 'endpoint', None):
            raw = self.endpoint.feed(raw, self.user_speaking)
            if not raw:
                return
        if self.validation and self.turn and self.user_speaking:
            now = time.monotonic()
            last = self.turn.get('mic_last')
            self.turn['mic_last'] = now
            self.turn['mic_packets'] = self.turn.get('mic_packets', 0) + 1
            if last is not None:
                self.turn['mic_gap_ms'] = max(self.turn.get('mic_gap_ms', 0), round((now - last) * 1000, 2))
        provider = self.provider
        if self.native_input():
            provider.append_pcm(raw)
        else:
            await self.send_voice_input(provider, raw)
        if (
            self.commands.guarded
            and provider is self.provider
            and self.can_track_followup()
            and db >= max(-34, cfg.get('listen_db_threshold', -40))
        ):
            self.turn_watch.after_stop_audio(self, time.monotonic(), len(raw))

    async def _during_playback(self, raw, rms, db, cfg):
        if not cfg.get('barge_in_enabled', False):
            self.reset_auxiliary_buffer()
            self._reset_barge()
            self.commands.capture(self, raw, rms, db)
            return
        if db < cfg.get('barge_in_db_threshold', -24):
            self._reset_barge()
            return
        self.barge_in_preroll.append(raw)
        self.barge_in_streak_ms += len(raw) / 32
        if self.barge_in_streak_ms + 1e-6 < self.voice_policy.barge_ms:
            return
        preroll = pcm_packets(self.barge_in_preroll.take())
        self._reset_barge()
        provider, epoch = self.provider, self.wake_epoch
        await self.interrupt(source='voice')
        if self.closed or epoch != self.wake_epoch or provider is not self.provider or not self.awake:
            return
        self.user_speaking = True
        self.last_playback_ended_at = 0.0
        for frame in preroll:
            if self.closed or epoch != self.wake_epoch or provider is not self.provider or not self.awake:
                return
            if self.auxiliary_active():
                await self.feed_auxiliary(frame)
            elif provider:
                await self.send_voice_input(provider, frame)

    async def listen(self, listen_id=None):
        if listen_id is not None and (type(listen_id) is not int or not 1 <= listen_id <= 2147483647):
            raise ValueError('Invalid listen id')
        epoch = self.wake_epoch
        await self.check_wake_ready()
        if epoch != self.wake_epoch or self.closed:
            return
        self.wake_listening = True
        await self.sleep_voice()
        if self.closed or not self.wake_listening or epoch + 1 != self.wake_epoch:
            return
        await self.emit(
            'listen_ready',
            listen_id=listen_id,
            word=self.current_wake_word(),
            timeout_seconds=self.voice_settings.get('idle_timeout_seconds', TIMEOUT_SECONDS),
        )

    async def _cancel_wake_check(self):
        task = self.wake_task
        self._probe_parts = None
        probe = getattr(self, '_probe_task', None)
        if probe and probe is not task and probe is not asyncio.current_task() and not probe.done():
            probe.cancel()
        if task is asyncio.current_task():
            return
        self.collecting_wake = False
        self.wake_pending.clear()
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def sleep_voice(self):
        await self._cancel_wake_check()
        self.wake_epoch += 1
        self.awake = False
        self.wake_buffer.reset()
        self.stop_cmd_buffer.reset()
        self.reset_auxiliary_buffer()
        self.wake_pending.clear()
        self.suspend_actions()
        self.user_speaking = False
        self._reset_barge()
        epoch = self.wake_epoch
        self.turn_watch.onset = self.turn_watch.followup = None
        self.wake_timing = {}
        self._wake_replayed = False
        self.commands.probe = None
        await self.stop_provider(
            'disconnected' if self.closed else ('idle_sleep' if self.wake_listening else 'stopped')
        )
        if (
            self.awake
            or epoch != self.wake_epoch
            or (self.collecting_wake and self.wake_task is not asyncio.current_task())
        ):
            return
        await self.emit(
            'wake_state',
            state='waiting' if self.wake_listening else 'off',
            word=self.current_wake_word(),
            listening=self.wake_listening,
        )

    async def stop_listening(self):
        self.wake_listening = False
        await self.sleep_voice()

    def _pending_speech(self):
        floor = self.voice_settings.get('listen_db_threshold', -40)
        return any(db_from_rms(audioop.rms(frame, 2)) >= floor for frame in pcm_packets(self.wake_pending.data))

    def _wake_current(self, epoch):
        return not self.closed and self.wake_listening and self.wake_epoch == epoch

    async def _drain_wake_audio(self, epoch):
        if not self._wake_current(epoch) or not self._pending_speech():
            return
        provider = self.provider
        if self.native_input() and provider:
            pending = wake_preroll(self.wake_pending.take(), self._wake_replayed)
            provider.append_pcm(pending, history=True)
            return
        # One owner drains the queue. New packets cannot overtake it.
        while self.wake_pending.data and self._wake_current(epoch):
            for frame in pcm_packets(self.wake_pending.take()):
                if not self._wake_current(epoch) or provider is not self.provider:
                    return
                if self.auxiliary_active():
                    await self.feed_auxiliary(frame)
                elif provider:
                    await self.send_voice_input(provider, frame)

    def _recheck_wake(self, epoch):
        # A negative recognition can finish after the next keyword arrives.
        # Only samples acquired after the previous check are eligible.
        if not self.commands.guarded or not self._pending_speech():
            return False
        pending = self.wake_pending.take()
        self.wake_buffer.reset()
        for index in range(0, len(pending), 640):
            candidate = self.wake_buffer.feed(pending[index : index + 640])
            if candidate:
                self.wake_pending.append(pending[index + 640 :])
                self.wake_task = self.background_task(self.detect_wake(candidate, epoch))
                self.lifetime.counts['wake_recheck'] += 1
                return True
        return False

    async def detect_wake(self, pcm, epoch, early=None):
        check_at = early[1] if early else time.monotonic()
        if not self._wake_current(epoch):
            return
        self._wake_replayed = False
        wake_word = self.current_wake_word()
        wake_spec = self.current_wake_spec()
        avatar_id = self.current_avatar_id()
        try:
            self.prepare_voice_link(avatar_id, check_at)
            self.wake_checks += 1
            await self.emit('wake_state', state='checking', word=wake_word, listening=True)
            if early:
                recognized = early[0]
            else:
                recognized = await self.recognize_wake(pcm, 20)
            if epoch != self.wake_epoch or self.closed or not self.wake_listening:
                return
            if avatar_id != self.current_avatar_id() or wake_spec != self.current_wake_spec():
                await self.emit('wake_state', state='waiting', word=self.current_wake_word(), listening=True)
                return
            question = wake_question(recognized.get('text', ''), wake_spec)
            self.wake_timing = dict(
                wake_asr_ms=round((time.monotonic() - check_at) * 1000, 2),
                wake_pcm_ms=len(pcm) / 32,
                wake_pending_ms=len(self.wake_pending.data) / 32,
            )
            if question is None:
                if self._recheck_wake(epoch):
                    return
                await self.emit('wake_state', state='waiting', word=wake_word, listening=True)
                return
            self.wake_detections += 1
            self.awake = True
            self.wake_activity = time.monotonic()
            self.wake_buffer.reset()
            self.reset_auxiliary_buffer()
            await self.emit(
                'wake_detected',
                word=wake_word,
                has_question=bool(question),
                asr_seconds=recognized.get('inference_seconds'),
            )
            if not self._wake_current(epoch):
                return
            # An explicit question or speech in progress takes priority over the greeting.
            if not question and not self._pending_speech():
                await self.interrupt(source='new_input')
                if not self._wake_current(epoch):
                    return
                self.queue_welcome(check_at)
            if question and self.replay_wake_question():
                await self.start()
                if not self._wake_current(epoch):
                    return
                self._wake_replayed = True
                await self.send_voice_input(self.provider, pcm, history=True)
            elif question:
                await self.emit('user_text', text=question)
                if not self._wake_current(epoch):
                    return
                await self.text(question, from_wake=True, wake_check_at=check_at)
            else:
                await self.start()
            if epoch != self.wake_epoch or self.closed or not self.wake_listening:
                return
            await self._drain_wake_audio(epoch)
            if not self._wake_current(epoch):
                return
            self.collecting_wake = False
            await self.emit('wake_state', state='awake', word=wake_word, listening=True)
        except Exception as error:
            if self._wake_current(epoch) and avatar_id == self.current_avatar_id():
                await self.sleep_voice()
                # Releasing the provider can yield to a newer listen or role.
                if (not self._wake_current(epoch + 1) or self.awake
                        or avatar_id != self.current_avatar_id()):
                    return
                await self.report_error(
                    'wake', f'唤醒未完成，请再说一次“{wake_word}”：' + type(error).__name__, exc=error
                )
        finally:
            if self.wake_task is asyncio.current_task() or (
                epoch == self.wake_epoch and (not self.wake_task or self.wake_task.done())
            ):
                self.collecting_wake = False
                self.wake_pending.clear()
            await self.release_voice_link()

    async def _provider_audio(self, job, event):
        if (
            job.get('cancelled')
            or job.get('audio_done')
            or job.get('audio_capped')
            or job.get('tool_tag_leaked')
        ):
            return
        raw = base64.b64decode(event['delta'], validate=True)
        if len(raw) % 2:
            raise RuntimeError('Invalid provider PCM')
        if job['audio_bytes'] + len(raw) > MAX_AUDIO_BYTES or self.voice_queue_depth() > MAX_QUEUE_FRAMES:
            job['audio_capped'] = True
            self.report_audio_cap(job)
            self.finish_audio(job)
            return
        if not raw:
            return
        if 'first_pcm_at' not in job:
            job['first_pcm_at'] = time.monotonic()
            job['first_chunk_ms'] = round(len(raw) / 48, 2)
            raw = self.first_voice_chunk(job, raw)
            trace = job['turn'].get('trace')
            if trace:
                trace.data['tool_used'] = bool(job['turn'].get('loops'))
                trace.finish('first_pcm', job['first_pcm_at'], event)
        job['audio_bytes'] += len(raw)
        job['delta_count'] += 1
        if 'first_sound_at' not in job and audioop.rms(raw, 2) > 160:
            job['first_sound_at'] = time.monotonic()
            if job['turn'].get('trace'):
                job['turn']['trace'].arrival('voiced_pcm', event)
        enqueue_pcm(job, raw, self.enqueue)
        await self.emit('audio_progress', response_id=job['id'], seconds=job['audio_bytes'] / 48000)

    def finish_audio(self, job):
        finish_pcm(job, self.enqueue)
