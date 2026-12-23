"""Local ASR for explicit playback commands, scoped to one reply and one mic.

The microphone remains shielded during playback. Only an explicit command may
stop it. A second phrase can already be in flight when local ASR returns.
"""
import asyncio
import time

import aiohttp

from human_turn_helpers import parse_stop_command, playback_command
from wake_gate import PcmTail, rms_from_db, wake_question, wav_bytes


class CommandProbe:
    def __init__(self, session, job):
        self.job = job
        self.provider = session.provider
        self.epoch = session.wake_epoch
        self.interrupting = False
        self.tail = PcmTail(3000)  # 2.5 s recognizer budget + 450 ms echo shield
        self.speech_bytes = 0
        self.speech = asyncio.Event()

    def current(self, session):
        if (session.closed or not session.awake or self.epoch != session.wake_epoch
                or self.provider is not session.provider or self.job['turn'] is not session.turn):
            return False
        if self.interrupting:
            return session.response is None and not session.user_speaking
        return (self.job is session.jobs.get(session.response) and session._is_speaking_window()
                and not self.job.get('cancelled') and not self.job.get('ended_at')
                and not session.turn.get('cancelled') and not session.turn.get('completed'))

    def listen(self, pcm, rms, floor):
        self.tail.append(pcm)
        if rms >= rms_from_db(floor):
            self.speech_bytes += len(pcm)
            if self.speech_bytes >= 100 * 32:
                self.speech.set()

    async def heard_followup(self):
        if not self.speech.is_set():
            try:
                await asyncio.wait_for(self.speech.wait(), timeout=.40)
            except asyncio.TimeoutError:
                return False
        return True


class PlaybackCommands:
    def __init__(self, guarded):
        self.guarded = guarded
        self.probe = None

    def capture(self, session, raw, rms, db):
        cfg = session.gateway.settings.value
        threshold = cfg.get('barge_in_db_threshold', -24)
        listen_db = cfg.get('listen_db_threshold', -40)
        if self.guarded and self.probe and self.probe.current(session):
            self.probe.listen(raw, rms, max(listen_db + 6, threshold - 8))
            return
        job = session.jobs.get(session.response)
        buf = session.stop_cmd_buffer
        if (not job or job['turn'] is not session.turn or job.get('ended_at')
                or job.get('cancelled') or session.turn.get('completed')):
            buf.reset()
            return
        if self.guarded:
            pcm, quiet = buf.feed_command(raw, rms, job, threshold, listen_db)
        else:
            pcm = buf.feed(raw if db >= threshold else bytes(len(raw)))
            quiet = False
        if not pcm or not .18 <= len(pcm) / 32000 <= 4.5:
            return
        if session.stop_cmd_task and not session.stop_cmd_task.done():
            return
        self.probe = CommandProbe(session, job)
        session.stop_cmd_task = session.background_task(self._detect(session, self.probe, pcm, quiet))

    async def _detect(self, session, probe, pcm, quiet):
        http = getattr(session.gateway, 'http', None)
        try:
            if not http or not probe.current(session):
                return
            try:
                async with http.post('http://127.0.0.1:8780/transcribe', data=wav_bytes(pcm),
                                     headers={'X-Avatar-ASR':'1', 'Content-Type':'audio/wav'},
                                     timeout=aiohttp.ClientTimeout(total=2.5)) as response:
                    response.raise_for_status()
                    result = await response.json()
            except (asyncio.TimeoutError, aiohttp.ClientError, ValueError):
                session.lifetime.counts['command_asr_errors'] += 1
                return
            text = str(result.get('text') or '').strip() if isinstance(result, dict) else ''
            if not text or not probe.current(session):
                return
            if self.guarded:
                await self._handle_audio(session, probe, pcm, text, quiet)
            else:
                await self._handle_text(session, text)
        finally:
            if self.probe is probe:
                self.probe = None

    async def _handle_audio(self, session, probe, pcm, text, quiet):
        action = playback_command(text, session.current_wake_spec(), probe.job.get('text'), quiet=quiet)
        if not action:
            return
        if action == 'wake' and not await probe.heard_followup():
            return
        if not probe.current(session) or self.probe is not probe:
            return
        session.wake_activity = time.monotonic()
        counts = session.lifetime.counts
        counts['quiet_stops' if quiet else 'voice_stops'] += 1
        probe.interrupting = True
        await session.interrupt(source='voice')
        if action == 'stop' and not await probe.heard_followup():
            return
        if not probe.provider or not probe.current(session) or self.probe is not probe:
            return
        # For two phrases skip the spoken stop itself. For a continuous request
        # use the complete original audio, never an ASR transcript or a guess
        # at the boundary between words. No newer mic packet can overtake it.
        followup = (pcm if action == 'question' else b'') + probe.tail.take()
        session.last_playback_ended_at = 0.
        probe.provider.append_pcm(followup, history=True)
        counts['command_followups'] += 1

    @staticmethod
    async def _handle_text(session, text):
        spec = session.current_wake_spec()
        parsed = parse_stop_command(text, spec)
        if parsed:
            kind, rest = parsed
            session.wake_activity = time.monotonic()
            if kind == 'stop_only':
                await session.interrupt(source='voice')
            elif rest:
                await session.emit('user_text', text=rest)
                await session.text(rest, source='voice')
            return
        question = wake_question(text, spec)
        if question:
            session.wake_activity = time.monotonic()
            await session.emit('user_text', text=question)
            await session.text(question, from_wake=True, source='voice')
