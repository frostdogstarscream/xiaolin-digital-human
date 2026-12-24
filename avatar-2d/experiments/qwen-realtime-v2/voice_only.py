"""Headless speech connection. No HTTP host, player, GPU, tracks or peer required."""
import asyncio
from collections import deque
from dataclasses import dataclass
import time

from realtime_models import channel_for
from turn_manager import RecentIds
from voice_engine import VoiceInteraction, VoicePolicy


@dataclass(frozen=True, slots=True)
class AudioBlock:
    generation: int
    response: str
    pcm: bytes
    start: bool
    end: bool


class AudioConversation(VoiceInteraction):
    """Use the shared mic, wake, interruption and resampling code with a PCM sink.

    The trusted host supplies a connected provider factory and an ASR callback.
    It drives receive() or passes an already received ModelEvent to accept().
    take() is called at playout, so queued bytes are never counted as heard.
    """
    def __init__(self, avatar, wake_word, connect, recognize, *, notify=None,
                 barge_ms=400, idle_seconds=40, config=None):
        if not avatar or not wake_word or not callable(connect) or not callable(recognize):
            raise ValueError("Missing voice session configuration")
        self.avatar = avatar
        self.word = wake_word
        self._connect = connect
        self._recognize = recognize
        self._notify = notify
        self.voice_settings = dict(config or {})
        self.voice_settings.setdefault("barge_in_enabled", True)
        self.voice_settings["idle_timeout_seconds"] = idle_seconds
        super().__init__(self.voice_settings, VoicePolicy(barge_ms=barge_ms))
        self.idle = asyncio.Event()
        self.idle.set()
        self.provider = self.turn = self.response = None
        self.jobs = {}
        self.generation = 0
        self._output = deque()
        self._retired = RecentIds()
        self.background = set()
        self.validation = self.closed = False
        self.dlog = self
        self.counters = {}
        self._closing = None

    def current_avatar_id(self):
        return self.avatar

    def current_wake_spec(self):
        return self.word

    def queued_playback(self):
        return bool(self._output)

    def voice_queue_depth(self):
        return len(self._output)

    def native_input(self):
        return bool(self.provider and channel_for(self.provider).native_input)

    def duplex_active(self):
        return bool(self.provider and channel_for(self.provider).duplex)

    def background_task(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.background.add(task)
        def finish(done):
            self.background.discard(done)
            if not done.cancelled() and done.exception():
                self.count("background_error")
        task.add_done_callback(finish)
        return task

    def count(self, metric):
        self.counters[metric] = self.counters.get(metric, 0) + 1

    def update_turn(self, key, *, status, **kwargs):
        self.count(status)

    def report_audio_cap(self, job):
        self.count("audio_cap")

    async def emit(self, event, **details):
        if self._notify and not self.closed:
            await self._notify(event, **details)

    async def report_error(self, stage, message, **details):
        self.count(stage + "_error")
        await self.emit("error", stage=stage)

    async def _during_playback(self, raw, rms, db, cfg):
        # There is no second ASR command service in a headless call.
        if not cfg.get("barge_in_enabled"):
            self._reset_barge()
            return
        await super()._during_playback(raw, rms, db, cfg)

    def can_track_followup(self):
        return False

    def auxiliary_active(self):
        return False

    auxiliary_running = auxiliary_active

    def reset_auxiliary_buffer(self):
        pass  # No auxiliary dialogue or action queue in a voice-only connection.

    suspend_actions = reset_auxiliary_buffer

    async def cancel_auxiliary(self):
        pass

    async def check_wake_ready(self):
        if self.closed:
            raise RuntimeError("Closed voice connection")

    def prepare_voice_link(self, avatar, checked_at):
        pass  # No speculative connection.

    async def release_voice_link(self):
        pass

    def queue_welcome(self, checked_at):
        self.count("wake_ready")  # The host may attach its own welcome cue.

    def replay_wake_question(self):
        return True

    async def recognize_wake(self, raw, timeout):
        return await asyncio.wait_for(self._recognize(raw), timeout)

    async def start(self):
        epoch = self.wake_epoch
        if self.provider or not self._wake_current(epoch) or not self.awake:
            return
        fresh = await self._connect()
        if not self._wake_current(epoch) or not self.awake or self.provider is not None:
            await channel_for(fresh).close()
            return
        self.provider = fresh
        self._retired = RecentIds()
        self.count("connected")

    async def receive(self):
        current = self.provider
        if not current or not self.awake or self.closed:
            return False
        return await self.accept(current, await channel_for(current).receive())

    async def accept(self, provider, incoming):
        if self.closed or not self.awake or provider is None or provider is not self.provider:
            return False
        event, kind, rid = incoming.payload, incoming.kind, incoming.response_id
        if kind == "input_audio_buffer.speech_started":
            if self.response:
                await self.interrupt(source="new_input")
                if self.closed or self.provider is not provider:
                    return False
            self.user_speaking = True
            self.wake_activity = time.monotonic()
            return True
        if kind == "input_audio_buffer.speech_stopped":
            self.user_speaking = False
            self.wake_activity = time.monotonic()
            return True
        if kind == "response.created":
            rid = event["response"]["id"]
            if not rid or rid in self._retired or self.response is not None:
                return False
            self.idle.clear()
            self.response = rid
            self.turn = dict(id=rid, source="voice")
            self.jobs = {rid: dict(turn=self.turn, id=rid, generation=self.generation, audio_bytes=0,
                                   delta_count=0, pending=b"", rate_state=None, started=False)}
            return True
        rid = rid or (event.get("response") or {}).get("id")
        if not rid or rid != self.response or rid in self._retired:
            return False
        job = self.jobs[rid]
        if kind == "response.audio.delta":
            if job.get("audio_done"):
                return False
            if event.get("item_id"):
                job["item_id"] = event["item_id"]
            await self._provider_audio(job, event)
            return True
        if kind in ("response.audio.done", "response.done"):
            status = (event.get("response") or {}).get("status", "completed")
            if status != "completed":
                self.clear_local()
            elif not job["audio_bytes"]:
                self.clear_local()
                self.count("empty_response")
            else:
                self.finish_audio(job)
            return True
        return False

    def first_voice_chunk(self, job, raw):
        return raw

    def enqueue(self, job, raw, end=False):
        if job["generation"] != self.generation or job.get("cancelled"):
            return
        for offset in range(0, len(raw), 640):
            part = raw[offset:offset+640]
            self._output.append(AudioBlock(self.generation, job["id"], part,
                                            not job["started"], end and offset+640 >= len(raw)))
            job["started"] = True
            job["enqueued_ms"] = job.get("enqueued_ms", 0) + len(part)/32

    def take(self, generation):
        if self.closed or generation != self.generation or not self._output:
            return None
        block = self._output.popleft()
        job = self.jobs[block.response]
        job.setdefault("first_play_at", time.monotonic())
        job["exact_played_ms"] = job.get("exact_played_ms", 0) + len(block.pcm)/32
        self.playback_active = not block.end
        if block.end:
            job["ended_at"] = self.last_playback_ended_at = self.wake_activity = time.monotonic()
            self._retired.add(self.response)
            self.turn["completed"] = True
            self.response = None
            self.idle.set()
        return block

    def clear_local(self):
        self.generation += 1
        if self.response:
            self._retired.add(self.response)
            self.turn["cancelled"] = True
            self.jobs[self.response]["cancelled"] = True
        self._output.clear()
        self.response = None
        self.idle.set()
        self.playback_active = self.user_speaking = False
        self._reset_barge()

    async def _finish_interrupt_upstream(self, previous, provider, active, item, played_ms):
        if not active or provider is not self.provider or previous is not self.turn or self.closed:
            return
        channel = channel_for(provider)
        await channel.cancel(owner=previous["id"])
        if item and played_ms > 0 and self.turn is previous and self.provider is provider and not channel.owned_cancel:
            await channel.truncate(item, self.upstream_position(item, played_ms))

    async def tick(self, now):
        if self.should_sleep(now, self.voice_settings["idle_timeout_seconds"]):
            await self.sleep_voice()
            return True
        return False

    async def stop_provider(self, reason):
        provider, self.provider = self.provider, None
        self.clear_local()
        self.jobs.clear()
        self.last_interrupted = None
        self.turn = None
        self.last_playback_ended_at = 0.
        if provider is not None:
            await channel_for(provider).close()

    async def close(self):
        if self._closing is None:
            self.closed = True
            self._closing = asyncio.create_task(self._shutdown())
        await asyncio.shield(self._closing)

    async def _shutdown(self):
        try:
            await self.stop_listening()
        finally:
            tasks = tuple(self.background)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
