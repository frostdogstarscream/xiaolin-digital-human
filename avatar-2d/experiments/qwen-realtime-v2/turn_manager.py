"""Provider-scoped microphone event ownership. Never infer the active input from arrival order."""
from collections import deque
import asyncio
import re
import aiohttp
from adaptive_endpoint import classify


def input_key(event):
    key=event.get('item_id')
    return key if isinstance(key,str) and 0<len(key)<=256 else None


def register(inputs,key,turn):
    if key:
        inputs[key]=turn
    if len(inputs)>128:
        for old in list(inputs)[:-64]:
            inputs.pop(old,None)


def accept(session,event,phase):
    turn=session.inputs.get(input_key(event))
    if not turn or turn.get('source')!='voice':
        return None
    if phase=='stop' and (turn is not session.turn or turn.get('cancelled')
                          or turn.get('completed') or 'speech_stop_at' in turn):
        return None
    if phase=='asr':
        if turn.get('asr_received'):
            return None
        turn['asr_received']=True
    return turn

class RecentIds:
    """Small ordered tombstone set. Response ids are scoped to a provider connection."""

    def __init__(self, limit=256):
        self.limit = limit
        self.ids = {}

    def add(self, key):
        self.ids[key] = None
        if len(self.ids) > self.limit:
            del self.ids[next(iter(self.ids))]

    def __contains__(self, key):
        return key in self.ids

    def __len__(self):
        return len(self.ids)


def remember_job(jobs, job):
    """Apply the same retention policy to welcome, model and tool replies."""
    jobs[job['id']] = job
    if len(jobs) > 128:
        for rid in list(jobs)[:-64]:
            jobs.pop(rid, None)


class PlaybackClock:
    """Count every sent audio frame even while the browser control socket is slow."""

    def __init__(self):
        self.frames = 0
        self.last_notice = -999.
        self.finished = False
        self.notices = deque()
        self.sender = None

    def advance(self, job, event, chunk):
        start = event.get('status') == 'start'
        if self.finished or (start and self.frames) or (not self.frames and not start):
            return False
        self.frames += 1
        self.finished = bool(event.get('end'))
        played = float(event.get('played_ms', self.frames * chunk / 16))
        job['exact_played_ms'] = played
        due = self.finished or played - self.last_notice >= 240
        if due:
            self.last_notice = played
        # Only adjacent, ordinary progress updates can replace each other.
        # Never coalesce a start, motion transition or terminal callback.
        ordinary = not (start or self.finished or event.get('motion_start'))
        if ordinary and not due:
            return False
        if self.notices and self.notices[-1][3] and (ordinary or self.finished):
            self.notices.pop()
        self.notices.append((event, played, due, ordinary))
        return True


class TurnWatch:
    """Detect a lost terminal event. Never infer a sentence end or replay a request."""

    def __init__(self):
        self.marker = self.since = None
        self.followup = None
        self.onset = None

    def heard(self, session, now):
        # ASR-start can arrive after the standby deadline. A bounded grace
        # period protects an onset without letting background noise hold a lease.
        onset = self.onset
        if not onset or onset[0] != session.wake_epoch or now-onset[2] > .45:
            self.onset = (session.wake_epoch, now, now)
        else:
            self.onset = (onset[0], onset[1], now)

    def starting(self, session, now):
        onset = self.onset
        return bool(onset and onset[0] == session.wake_epoch
                    and now-onset[2] < 1.25 and now-onset[1] < 3.)

    def mark_stop(self, session, now):
        # A delayed follow-up is ordinary live audio, not command replay.
        # Arm a short observation window, not a deadline for the visitor.
        self.followup = None
        if session.turn and session.awake:
            session.turn['_listen_after_stop'] = (session.wake_epoch, now, now, 0)

    def after_stop_audio(self, session, now, nbytes):
        turn = session.turn
        state = turn.get('_listen_after_stop') if turn and turn.get('cancelled') else None
        if not state or self.followup or session.user_speaking:
            return
        epoch, start, last, size = state
        if not session.awake or epoch != session.wake_epoch or now-start > 12:
            turn.pop('_listen_after_stop', None)
            return
        size = (size if now-last <= .4 else 0) + nbytes
        if size < 240 * 32:
            turn['_listen_after_stop'] = (epoch, start, now, size)
            return
        turn.pop('_listen_after_stop', None)
        session.wake_activity = now
        self.awaiting_followup(session, now)
        session.lifetime.counts['post_stop_inputs'] += 1

    def awaiting_followup(self, session, now):
        # A command cancelled the old turn. Until ASR starts a new one there
        # is no active turn to protect with the normal dialogue watchdog.
        self.followup = (session.provider, session.turn, session.wake_epoch)
        self.marker, self.since = session.provider.input_progress(), now

    def inspect(self, session, now):
        turn = session.turn
        if self.followup is not None:
            provider, owner, epoch = self.followup
            if (provider is session.provider and turn is owner and session.awake
                    and epoch == session.wake_epoch and not session.user_speaking):
                marker = provider.input_progress()
                if marker != self.marker:
                    self.marker, self.since = marker, now
                elif now - self.since >= 6:
                    self.followup = None
                    return 'followup_timeout'
                return None
            self.followup = None
            self.marker = None
        if not session.awake or not session.provider or not turn or turn.get('cancelled'):
            self.marker = None
            return None
        job = session.jobs.get(session.response) or {}
        if turn.get('completed') and session.idle.is_set():
            self.marker = None
            return None
        if session.user_speaking:
            # Continuous speech can last arbitrarily long. The deadline only
            # starts on inactivity, with ample margin for natural pauses.
            phase = "input"
            marker = (turn['id'], phase, session.last_voice_at)
        else:
            phase = "playback" if job.get('audio_bytes') else "reply"
            marker = (turn['id'], phase, job.get('id'), job.get('audio_bytes'),
                      job.get('exact_played_ms'), job.get('ended_at'), turn.get('loops'),
                      len(job.get('text', '')), session.p.asr.queue.qsize())
        if marker != self.marker:
            self.marker, self.since = marker, now
        elif now - self.since >= 20:
            return phase + "_timeout"
        return None


def missing_words(transcript, independent):
    def normalize(value):
        return re.sub(r'[^a-z0-9一-鿿]', '', value.lower())
    a, b = normalize(transcript), normalize(independent)
    return (len(a) >= 2 and len(b) >= len(a)+2
            and (b.startswith(a) or b.endswith(a)))


def streaming_pause(text):
    """Hold a streaming VAD only for a likely unfinished construction.

    Unlike a final transcript, the local probe precedes the model endpoint.
    Short but valid questions such as a price or location must pass through.
    """
    verdict = classify(text)
    if verdict != 'normal':
        return verdict
    words = re.sub(r'[\s，。！？、；：,.?!;:]+$', '', text.strip())
    if re.search(
        r'(?:是(?:在|从)?哪一?年|在哪一?年|是在哪一?|有多少(?:名|位|个|家|条|件|种|座)|'
        r'有几(?:名|位|个|家|条|件|种|座)|能听(?:到|见|得到)?[你我他她](?:说)?|'
        r'能听(?:到|见|得到)?|请帮我把|能不能帮我)$', words
    ):
        return 'hold'
    return verdict


def unfinished_clause(text):
    """A provider final can still be a dangling clause or an unfinished quantity."""
    words = re.sub(r'[\s，。！？、；：,.?!;:]+$', '', text.strip())
    if not words or words.endswith(('吗','呢','么','啊','吧','呀')):
        return False
    if streaming_pause(words) == 'hold':
        return True
    return bool(re.search(
        r'(?:是(?:在|哪|从)?|在哪一?|哪一|多少(?:名|位|个)?|有几[个名位]?|'
        r'在(?:哪一?年|什么时候)|能不能|能否|听到|听得到|听见|[你我他她]的|'
        r'[能可]以?听(?:到|见|得到)?[我你他她]?|(?:请问|我想问|我想了解).{1,6})$', words
    ))


async def recover_tail(session, provider, turn, now):
    """Recover only the active input, before publishing its first result."""
    window = getattr(provider, 'input_window', None)
    if not window or provider.duplex:
        return False
    epoch = session.wake_epoch
    revision = session.voice_settings.get('revision')
    generation = window.generation

    def current():
        return (session.provider is provider and session.turn is turn and not session.closed
                and session.awake and epoch == session.wake_epoch and not session.response
                and not turn.get('cancelled') and not turn.get('completed')
                and session.voice_settings.get('revision') == revision
                and provider.input_window is window and window.generation == generation)

    early = window.premature(now, provider.input_progress()[2])
    if (not early and current() and not window.resumed and not turn.get('tail_retried')
            and not window.overflow and window.voiced >= 160*32 and provider.pending):
        final = provider.pending[0]
        if (final.get('type') == 'conversation.item.input_audio_transcription.completed'
                and session.inputs.get(input_key(final)) is turn
                and unfinished_clause(final.get('transcript') or '')):
            session.lifetime.counts['pause_waited'] += 1
            early = await window.wait_for_continuation(now)
            if not current():
                return session.provider is not provider
    if (not early and current() and not window.overflow and window.max_pause >= 540*32
            and not turn.get('tail_retried') and provider.pending):
        # The adapter queues the final transcript immediately behind the stop.
        # Only inspect the matching item. Never substitute the local ASR text.
        final = provider.pending[0]
        if (final.get('type') == 'conversation.item.input_audio_transcription.completed'
                and session.inputs.get(input_key(final)) is turn):
            before = window.last_voice
            try:
                independent = await session.recognize_tail(window.joined())
            except (asyncio.TimeoutError, aiohttp.ClientError, ValueError):
                independent = ''
            if session.provider is not provider:
                return True
            early = (window.last_voice != before or
                     missing_words(final.get('transcript') or '', independent))
            session.lifetime.counts['pause_checked'] += 1
    if not current():
        # Late checks must not clear a replacement turn's collected audio.
        return session.provider is not provider
    if not early:
        window.clear()
        return False
    counts = session.lifetime.counts
    counts['early_voice_end'] += 1
    # Never retry tools, an already delivered answer, or a recovery itself.
    fresh = None if turn.get('tail_retried') or window.overflow else provider.retry_current_input()
    if fresh:
        adopted = await session.lifetime.replace_for_question(
            provider, fresh, lambda: current() and not window.overflow)
        if adopted:
            # No yield after adoption. Include the speech received during
            # the handshake, then hand off to ordinary live input.
            turn['tail_retried'] = True
            turn['awaiting_rebind'] = True
            fresh.append_pcm(window.joined(), history=True)
            window.clear()
            counts['voice_tail_recovered'] += 1
            return True
    if not current():
        # Manual cancellation can leave the same reader serving a new turn.
        # The caller rechecks event ownership before processing the stop.
        return session.provider is not provider
    counts['voice_tail_rejected'] += 1
    await session.sleep_voice()
    if not session.awake and not session.closed:
        await session.emit('error',message='刚才的问题没有听完整，请重新唤醒后再说一次。')
    return True
