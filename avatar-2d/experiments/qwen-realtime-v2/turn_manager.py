"""Provider-scoped microphone event ownership. Never infer the active input from arrival order."""
from collections import deque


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
