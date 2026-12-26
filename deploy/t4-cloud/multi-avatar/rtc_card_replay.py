"""Construct an ephemeral PCM replay fixture for two pinned, isolated gateways.

This file is excluded from the runtime package. It accepts only the known
calibration phrase. No endpoint for submitting sound, files, URLs or text.
"""
from hashlib import sha256

from rtc_standby_fixture import _INJECTION


ORIGINAL = '9cfd7132494965291df4f6328024b0424da490ae2968da361c30726a75d841aa'
CANDIDATE = '385078fc02452b2626814980a4a8b7727596ded6d49c70fc4596962da3d1a272'
SAMPLE = 'e225caad1e191c604f15eeee6508c549d7dcf116ee9466e8859c1fbb7c624fba'
CYCLES = 6


def once(source, match, replacement):
    if source.count(match) != 1:
        raise ValueError('Unexpected input for isolated replay')
    return source.replace(match, replacement)


BODY = '''
_trial_card = dict(sent=0, samples=0, blocked=0, generation=None, enqueue_us=None)
def _send_card(gateway, session, message):
    if (message != dict(type="rtc_calibration", key=os.environ['AVATAR_STANDBY_FIXTURE'])
            or not gateway.owner or session is not gateway.owner or session.closed
            or not session.wake_listening or session.awake or session.provider or session.fay_active
            or not session.pc or session.pc.connectionState != "connected"
            or not session.p or not session.p.asr.queue.empty() or session.jobs
            or _trial_card['sent'] or _trial_card['blocked'] or _standby_counts['model']
            or _standby_counts['external']):
        _trial_card['blocked'] += 1
        raise RuntimeError("Not the waiting calibration session")
    path = Path("/formal/fixture.pcm")
    if path.is_symlink() or not path.is_file() or path.stat().st_size != 98344:
        raise RuntimeError("Missing reference")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != "EXPECTED_HASH":
        raise RuntimeError("Wrong reference")
    _trial_card.update(sent=1, generation=session.p.generation)
    start = time.perf_counter_ns()
    session._enqueue_filler_pcm(data * REPEATS)
    _trial_card.update(samples=len(data)*REPEATS//2, enqueue_us=(time.perf_counter_ns()-start)//1000)
'''


def build(source):
    if type(source) is not bytes or sha256(source).hexdigest() not in (ORIGINAL, CANDIDATE):
        raise ValueError('Unregistered gateway')
    text = source.decode('utf8')
    candidate = sha256(source).hexdigest() == CANDIDATE
    bind = ('from realtime_models import ModelBinding\n' if candidate else
            'from seeduplex import SeedConnection, seed_available\n')
    guard = once(_INJECTION, 'or os.environ.get("AVATAR_RTC_TRIAL") != "b3"',
                 'or os.environ.get("AVATAR_RTC_TRIAL") or os.environ.get("AVATAR_CALIBRATION_ONLY") != "fixed"')
    if not candidate:
        guard = once(guard, 'ModelBinding.connect = _standby_reject\n', '')
    text = once(text, bind, bind + guard + BODY.replace('EXPECTED_HASH', SAMPLE).replace('REPEATS', str(CYCLES)))
    health = "            status='ready',\n            kiosk=kiosk.ENABLED,"
    text = once(text, health, health + """
            standby_fixture=dict(_standby_counts), replay=dict(_trial_card),
            same_generation=bool(session and session.p and session.p.generation==_trial_card['generation']),""")
    weather = '    async def _fetch_xuzhou_weather(self):\n'
    text = once(text, weather, weather + '        return dict(ok=False)\n')
    start = "                        if kind=='media_metrics':"
    text = once(text, start, """                        if kind=='rtc_calibration':
                            _send_card(self,session,data)
                        elif kind=='media_metrics':""")
    compile(text, 'ephemeral-rtc-replay', 'exec')
    return text.encode('utf8')
