"""Local ASR for playback commands and unambiguous role questions.

The microphone remains shielded during playback. A second phrase can
already be in flight when local ASR returns.
"""
import asyncio
import audioop
import re
import time

import aiohttp

from human_turn_helpers import acknowledged_prefix, parse_stop_command, playback_command
from wake_gate import PcmTail, db_from_rms, rms_from_db, wake_question, wav_bytes

# A stopped reply keeps its echo shield for this long. The command probe
# must own every mic block until the normal input path can take over.
ECHO_TAIL_SECONDS = .45


def suffix_candidate(pcm, text, spec):
    """Try a quiet interval near the stop. The result MUST be confirmed by ASR."""
    parsed = parse_stop_command(text, spec)
    if not parsed or parsed[0] != 'stop_and_ask':
        return None
    whole, rest = (re.sub(r'[\s，。！？、,.!?:：]', '', part) for part in (text, parsed[1]))
    if (not re.fullmatch(r'[\u4e00-\u9fff]+', whole)
            or not whole.endswith(rest) or len(rest) < 4 or len(whole) == len(rest)):
        return None
    # A character count only suggests where to look. Skip continuous sound,
    # leave at least 40 ms of pre-roll and never cut an ordinary utterance.
    level = rms_from_db(-36)
    rms = [audioop.rms(pcm[i:i+320], 2) for i in range(0, len(pcm), 320)]
    speech = [i for i, v in enumerate(rms) if v >= level]
    if not speech:
        return None
    a, b = speech[0], speech[-1]
    expected = a + (b - a) * (len(whole) - len(rest)) / len(whole)
    pauses = [i for i in range(a+20, b-20) if abs(i-expected) <= 15
              and max(rms[i-1:i+2]) < level]
    if not pauses:
        return None
    boundary = min(pauses, key=lambda i: abs(i-expected))
    return bytes(80*32) + pcm[(boundary-4)*320:], rest


async def recognize(http, pcm, timeout):
    async with http.post('http://127.0.0.1:8780/transcribe', data=wav_bytes(pcm),
                         headers={'X-Avatar-ASR':'1','Content-Type':'audio/wav'},
                         timeout=aiohttp.ClientTimeout(total=timeout)) as response:
        response.raise_for_status()
        result = await response.json()
    return str(result.get('text') or '').strip() if isinstance(result, dict) else ''


class CommandProbe:
    def __init__(self, session, job):
        self.job = job
        self.provider = session.provider
        self.epoch = session.wake_epoch
        self.interrupting = False
        self.tail = PcmTail(5000)  # ASR, optional 500 ms check and 1.2 s model handshake
        self.speech_bytes = 0
        self.speech = asyncio.Event()
        self.continuation_floor = self.last_packet = None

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
        self.last_packet = time.monotonic()
        if self.continuation_floor is not None:
            voiced = db_from_rms(rms) >= self.continuation_floor
            # Thresholds decide ownership, not which consonants survive.
            # Nothing is delivered until a follow-up is confirmed.
            self.tail.append(pcm)
            if voiced:
                self.speech.set()
            return
        self.tail.append(pcm)
        if rms >= rms_from_db(floor):
            self.speech_bytes += len(pcm)
            if self.speech_bytes >= 100 * 32:
                self.speech.set()

    async def heard_followup(self):
        if not self.speech.is_set():
            try:
                timeout = ECHO_TAIL_SECONDS if self.interrupting else .40
                await asyncio.wait_for(self.speech.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                return self.speech.is_set()
        return True

    async def continued_onset(self, listen_db):
        # The first 20-80 ms of a new word can straddle the echo shield.
        # Keep at most 240 ms, only if a normal mic packet confirms the
        # onset *after* the shield. Isolated playback tail is never replayed.
        if self.last_packet is None or time.monotonic() - self.last_packet > .12:
            return False
        edge = self.tail.take()[-240*32:]
        for i in range(0, len(edge), 640):
            if db_from_rms(audioop.rms(edge[i:i+640], 2)) >= listen_db:
                start=i
                while start>=640 and i-start<80*32 and any(edge[start-640:start]):
                    start-=640
                self.tail.append(edge[start:])
                break
        else:
            return False
        self.continuation_floor = listen_db
        try:
            await asyncio.wait_for(self.speech.wait(), timeout=.12)
        except asyncio.TimeoutError:
            pass
        return self.speech.is_set()


class PlaybackCommands:
    def __init__(self, guarded):
        self.guarded = guarded
        self.probe = None

    def holding_followup(self, session):
        return bool(self.probe and self.probe.interrupting and self.probe.current(session))

    def capture(self, session, raw, rms, db):
        cfg = session.voice_settings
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
        http = session.voice_asr
        try:
            if not http or not probe.current(session):
                return
            try:
                text = await recognize(http, pcm, 2.5)
            except (asyncio.TimeoutError, aiohttp.ClientError, ValueError):
                session.lifetime.counts['command_asr_errors'] += 1
                return
            if not text or not probe.current(session):
                return
            if self.guarded:
                await self._handle_audio(session, probe, pcm, text, quiet)
            else:
                await self._handle_text(session, text)
        finally:
            if self.probe is probe:
                self.probe = None

    async def _prepare_question(self, session, probe, pcm, text, spec):
        # An interrupted duplex link can report a final transcript with
        # hundreds of ms of this question still queued. Use a clean link
        # only for an unambiguous, independently verified standalone question.
        candidate = suffix_candidate(pcm, text, spec)
        if not candidate:
            return None
        suffix, expected = candidate
        library = session.voice_catalog()
        standalone = getattr(library, 'standalone_question', None)
        if not standalone or not standalone(expected):
            return None
        revision = session.voice_settings.get('revision')
        try:
            heard = await recognize(session.voice_asr, suffix, .50)
        except (asyncio.TimeoutError, aiohttp.ClientError, ValueError):
            return None
        def valid():
            return (self.probe is probe and probe.current(session)
                    and session.voice_catalog() is library
                    and session.voice_settings.get('revision') == revision)
        if re.sub(r'[\s，。！？、,.!?:：]', '', heard) != expected or not valid():
            return None
        fresh = probe.provider.new_kiosk_connection()
        if fresh is None:
            return None
        if not await session.lifetime.replace_for_question(probe.provider, fresh, valid):
            return None
        probe.provider = fresh
        return suffix

    async def _renew_after_stop(self, session, probe, *, holding=False):
        # The first independent utterance after a cancelled answer can wait
        # ~25s for ASR on the old socket. Do not race a second copy of it.
        if (self.probe is not probe or not probe.current(session)
                or not session.command_policy().renew_after_stop):
            return
        old = probe.provider
        library = session.voice_catalog()
        topic_for = getattr(library, 'exact_topic', None)
        if not topic_for or not getattr(old, 'kiosk_replies', None):
            return
        turn = probe.job['turn']
        topic = topic_for(turn.get('text') or '')
        revision = session.voice_settings.get('revision')
        if not topic or not turn.get('cancelled') or turn.get('revision') != revision:
            return
        fresh = old.new_kiosk_connection(catalog_topic=topic)
        if fresh is None:
            return
        # Speech can begin just after the echo window, while the new link
        # is dialing. Don't let the cancelled provider finalize that prefix.
        # Discard only the already rejected echo, not an accepted onset.
        if not holding:
            probe.tail.clear()
            probe.speech.clear()
            probe.continuation_floor = session.voice_settings.get('listen_db_threshold', -40)
        sent, marker = old.voiced_blocks, turn.get('_listen_after_stop')
        def valid():
            return (self.probe is probe and probe.current(session)
                    and old.voiced_blocks == sent and turn.get('_listen_after_stop') is marker
                    and session.voice_catalog() is library
                    and session.voice_settings.get('revision') == revision)
        adopted = await session.lifetime.replace_for_question(old, fresh, valid)
        if adopted:
            probe.provider = fresh
        prefix = 'held_' if holding else 'stop_'
        session.lifetime.counts[prefix + ('renewed' if adopted else 'retained')] += 1
        if not holding and valid() and probe.speech.is_set():
            await self._forward_onset(session, probe, probe.continuation_floor)
            session.lifetime.counts['stop_dial_speech'] += 1

    async def _send_history(self, session, probe, pcm):
        # Streaming-only adapters do not expose an audio queue or input clock.
        # Keep the original samples, including any arrivals while send yields.
        while pcm and self.probe is probe and probe.current(session):
            await session.send_voice_input(probe.provider, pcm)
            pcm = probe.tail.take()

    async def _forward_onset(self, session, probe, listen_db):
        # A single delivery to the current owner, including on dial failure.
        # A short noise must not arm the 240 ms follow-up watchdog.
        session.last_playback_ended_at = 0.
        pcm = probe.tail.take()
        if not hasattr(probe.provider, 'append_pcm'):
            await self._send_history(session, probe, pcm)
            return
        probe.provider.append_pcm(pcm, history=True)
        now = time.monotonic()
        for i in range(0, len(pcm), 640):
            block = pcm[i:i+640]
            if db_from_rms(audioop.rms(block, 2)) >= max(-34, listen_db):
                session.turn_watch.after_stop_audio(session, now, len(block))

    async def _handle_audio(self, session, probe, pcm, text, quiet):
        action = playback_command(text, session.current_wake_spec(), probe.job.get('text'), quiet=quiet)
        if not action and not quiet and session.direct_question(text, probe.job.get('text') or ''):
            action = 'question'
            session.lifetime.counts['direct_questions'] += 1
        if not action:
            return
        if action == 'wake' and not await probe.heard_followup():
            return
        if not probe.current(session) or self.probe is not probe:
            return
        counts = session.lifetime.counts
        counts['quiet_stops' if quiet else 'voice_stops'] += 1
        probe.interrupting = True
        await session.interrupt(source='voice', followup=action == 'question')
        if action == 'stop' and not await probe.heard_followup():
            if self.probe is not probe or not probe.current(session):
                return
            listen_db = session.voice_settings.get('listen_db_threshold', -40)
            if not await probe.continued_onset(listen_db):
                await self._renew_after_stop(session, probe)
                return
            await self._renew_after_stop(session, probe, holding=True)
            if self.probe is probe and probe.current(session):
                await self._forward_onset(session, probe, listen_db)
                counts['stop_onsets_preserved'] += 1
            return
        if not probe.provider or not probe.current(session) or self.probe is not probe:
            return
        if action in ('wake', 'stop'):
            # A separate question can start while the command ASR is still
            # running. The just-cancelled provider may finalize its first words
            # while the remainder is still arriving. Keep the original PCM.
            await self._renew_after_stop(session, probe, holding=True)
            if self.probe is not probe or not probe.current(session):
                return
        # Separate phrases have an exact boundary. For a joint request, only
        # remove a prefix if local ASR independently recovers every word of the
        # question. A timeout, changed character or no silence keeps all audio.
        original = pcm if action == 'question' else b''
        spec = session.current_wake_spec()
        prefixes = acknowledged_prefix(text, spec) if original else ()
        if prefixes and session.command_policy().verify_followup and hasattr(probe.provider, 'new_kiosk_connection'):
            suffix = await self._prepare_question(session, probe, pcm, text, spec)
            if not probe.current(session) or self.probe is not probe:
                return
            if suffix is None:
                counts['whole_followups'] += 1
            else:
                original, prefixes = suffix, ()
                counts['verified_followups'] += 1
        followup = original + probe.tail.take()
        session.last_playback_ended_at = 0.
        if not hasattr(probe.provider, 'append_pcm'):
            await self._send_history(session, probe, followup)
        elif prefixes:
            probe.provider.append_pcm(followup, history=True, command_prefixes=prefixes)
        else:
            probe.provider.append_pcm(followup, history=True)
        if hasattr(probe.provider, 'input_progress') and probe.current(session):
            session.turn_watch.awaiting_followup(session, time.monotonic())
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
