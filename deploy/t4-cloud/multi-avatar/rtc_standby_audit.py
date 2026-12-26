"""Evidence for the model-free, idle WebRTC study. Never grants a voice result."""
import csv
import hashlib
import json
import math
import re

from rtc_outage_audit import observation_summary, trace
from rtc_path_trial_audit import inspect
from rtc_refresh_audit import sample, stayed
from rtc_standby_fixture import clean
from rtc_standby_turn import confirm


PLAN = "c9817da007254ab9926987628b187fff62870c7a3fc03ecb4a339daf46d5b9f7"
FIXTURES = {
    'G': '05c23d55085e0fe49d21252e04b801c723cd79059977a8c726b5ee99e5777208',
    'N': 'a8c8ef176ab32813e9ba6b023f2cb27d85f701c7a0f81b56535fa7fcc53acbbc',
}
ROUTES = {'direct': 'direct', 'turn_udp': 'udp', 'turn_tcp': 'tcp'}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def schedule(path, stage):
    require(stage in FIXTURES and hashlib.sha256(path.read_bytes()).hexdigest() == PLAN, 'schedule')
    with path.open(encoding='utf8') as source:
        rows = [r for r in csv.DictReader(source) if r['slot'].startswith('R' + stage)]
    length, pilot = (56, 8) if stage == 'G' else (42, 6)
    require(len(rows) == length and all(
        row['slot'] == 'R' + stage + f'{n:02}' and row['model'] == 'none'
        and row['phase'] == ('pilot' if n < pilot else 'main') and row['questions'] == '0'
        and row['source'] == row['slot'][1:] for n, row in enumerate(rows)), 'scope')
    for n in range(pilot, length, 4):
        block = rows[n:n + 4]
        require(len({(r['case'], r['block']) for r in block}) == 1
                and ''.join(r['arm'] for r in block) in ('ABBA', 'BAAB'), 'block')
    return rows


def integer(value, lo=0, hi=2**53 - 1):
    return type(value) is int and lo <= value <= hi


def presentation(frames, peers):
    """Count observed frames, without treating callback count as presentedFrames.

    For a replacement, the only excluded interval in steady_fps is the one
    spanning the two real peers. Full-window delays and stalls always retain it.
    """
    require(type(frames) is list and 2 <= len(frames) <= 12000 and 1 <= len(peers) <= 2, 'frames')
    start, end = peers[0]['frameMs'], peers[-1]['questionsMs']
    require(integer(start) and integer(end, start + 12000), 'window')
    require(all(isinstance(f, list) and len(f) == 5 and integer(f[0], 1) and integer(f[1])
                for f in frames), 'metadata')
    require(all(a[1] <= b[1] for a, b in zip(frames, frames[1:])), 'clock')
    # Timestamp of a presented frame may slightly precede its JS callback.
    source = [f for f in frames if start - 100 <= f[1] <= end]
    require(len(source) >= 20 and source[0][1] <= start + 150 and source[-1][1] >= end - 500, 'edges')
    spans = [(a[1], b[1], b[0] - a[0]) for a, b in zip(source, source[1:])]
    gap = 0
    if len(peers) == 2:
        closed, new = peers[0]['closedMs'], peers[1]['frameMs']
        require(integer(closed, start, end) and integer(new, closed, end), 'switch')
        # If the output never stopped, do not classify a coincident short
        # frame as a stall. A switch with no unique gap stays in both totals.
        crossing = [(a, b) for a, b, _ in spans if a <= closed + 100 and b >= new - 100]
        if len(crossing) == 1:
            gap = crossing[0][1] - crossing[0][0]
        else:
            crossing = []
    else:
        crossing = []
    stable = [(b-a, k) for a, b, k in spans if (a, b) not in crossing]
    require(stable and all(0 < k <= 500 for _, k in stable), 'presented_frames')
    duration = source[-1][1] - source[0][1]
    require(duration - gap >= 8000, 'duration')
    count = sum(k for _, k in stable)
    stalls = [b-a for a, b, _ in spans if b-a >= 170]
    ordinary = [dt for dt, _ in stable if dt >= 170]
    gaps = sorted(b-a for a, b, _ in spans)
    return dict(duration_ms=duration, callbacks=len(source), presented=count + len(crossing),
                missed_callbacks=count-len(stable), callback_fps=round(1000 * len(spans) / duration, 3),
                window_fps=round(1000 * (count + len(crossing)) / duration, 3),
                steady_fps=round(1000 * count / (duration-gap), 3), switch_gap_ms=gap,
                gap_p95_ms=gaps[math.ceil(.95*len(gaps))-1], max_gap_ms=gaps[-1],
                stall_count=len(stalls), stall_ms=sum(stalls),
                steady_stalls=len(ordinary), steady_stall_ms=sum(ordinary))


def proof(events, plan, route):
    require(type(events) is list and 1 <= len(events) <= 18
            and all(type(e) is dict for e in events), 'events')
    peers = [e for e in events if not e.get('probe') and e.get('frameMs') is not None]
    require(peers and peers[-1].get('selected') == ('prflx' if route == 'direct' else route), 'selected')
    case, arm = plan['case'], plan['arm']
    outcome = 'as_planned'
    expected = ROUTES[plan['required_route']]
    extra = {}
    if plan['slot'].startswith('RG'):
        status = inspect(events, case, True)
        data = [e for e in events if e.get('data')]
        readings = [r for e in data for r in sample(e, arm == 'B', case == 'held')]
        if status['issues']:
            require(route == 'tcp' and stayed(events, case), 'path')
            outcome = 'retained_unverified'
        else:
            require(route == expected, 'route')
        initial = [r for r in readings if r['number'] == 1]
        extra.update(checks=len(data), initial_missing=sum(r['outcome'] != 'complete' for r in initial),
                     refreshed=len(readings) - len(initial), recovered=sum(
                         r['number'] > 1 and r['outcome'] == 'complete' for r in readings),
                     accepted=status['accepted'], held=status['held'], proof_gap_ms=status['presentation_gap_ms'],
                     max_age_ms=status['path_max_ms'])
    else:
        status = trace(events, case, arm)
        require(status['proof'] == 'observed' and route == expected, 'deadline')
        extra.update(observation_summary(events, case))
        for k in ('connecting_ms', 'checked_ms', 'close_ms', 'next_offer_ms', 'new_frame_ms', 'restored_ms'):
            extra[k] = status.get(k)
    return dict(outcome=outcome, transitions=len(peers)-1, **extra), peers


def validate_session(row, observations):
    stage = row['slot'][1]
    start, end = observations['id'], observations['after']
    require(start['slot'] == row['slot'], 'fixture')
    connections = confirm(start, observations['pre'], observations['post'], stage, FIXTURES[stage])
    site = start['site']['site']
    for snapshot in (start['site'], end['site']):
        require(snapshot['site'] == site and re.fullmatch('[0-9a-f]{12}', site)
                and snapshot['site idle'] is True and snapshot['tests'] == snapshot['restarts'] == 0
                and snapshot['gpu'].startswith('0, Tesla T4,') and snapshot['env'] is True, 'live')
    for h in (observations['pre'], observations['post']):
        require(clean(h['guarded']) and h['provider'] is False and h['gpu'][0] == 0
                and h['fps'] == 50 and h['restart'] == 0 and h['proof'] is (stage == 'G')
                and h['protection'] is (stage == 'N' and row['arm'] == 'B')
                and all(h[k] is True for k in ('site_ok', 'trial_idle', 'render_ok', 'relay', 'slice')), 'guard')
    watch, forward = observations['watch'], observations['forward']
    require(watch['safe'] is True and watch['busy'] is watch['parallel'] is False
            and integer(watch['signals'], 3) and watch['signals'] * 2.5 >= watch['elapsed'] > 0, 'watch')
    require(forward['opened'] == forward['closed'] > 0 and forward['active'] == forward['pending']
            == forward['opening_failed'] == 0, 'forward')
    result, nic = observations['browser'], observations['nic']
    require(result['stage'] == 'complete' and nic['exitCode'] == 0 and result['errors'] == result['refused'] == 0
            and re.fullmatch(r'\d+\.\d+\.\d+\.\d+', result['version']), 'browser')
    r = result['report']
    require(r['width'] == 1080 and r['height'] == 1920 and r['overflow'] == 0
            and all(r[k] is True for k in ('idle', 'connected', 'visible', 'endpoint'))
            and r['route'] in ROUTES.values(), 'media')
    counts, h = r['counters'], r['gateway']
    require(all(integer(counts[k], 0, 0) for k in ('model', 'text', 'failures'))
            and integer(counts['mic'], 1, 4) and h['h264'] is True
            and integer(h['model'], 0, 0) and integer(h['external'], 0, 0), 'silence')
    v, a = r['video'], r['audio']
    require(v['codec'] == 'video/h264' and v['frameWidth'] == 1080 and v['frameHeight'] == 1920
            and a['codec'] == 'audio/opus' and integer(v['framesDecoded'], 1)
            and all(integer(x[k], 1) for x in (a, v) for k in ('packetsReceived', 'bytesReceived')), 'tracks')
    require(nic['before'] == nic['after'] == 12 and integer(nic['bytes'], v['bytesReceived']+a['bytesReceived']), 'wlan')
    route = r['route']
    evidence, peers = proof(r['events'], row, route)
    stats = presentation(r['frames'], peers)
    return dict(gate='measured', route=route, model_attempts=0, external_tcp=0, edge=result['version'],
                before=nic['before'], after=nic['after'], wlan_bytes=nic['bytes'], watch_samples=watch['signals'],
                control_errors=forward['io_failed'], width=r['width'], height=r['height'],
                mic_bytes=h.get('micBytes'), listening=int(h.get('listening') is True),
                last_video_bytes=v['bytesReceived'], last_audio_bytes=a['bytesReceived'],
                last_decoded=v['framesDecoded'], last_dropped=v.get('framesDropped'),
                last_freezes=v.get('freezeCount'), last_freeze_ms=v.get('freezeMs'),
                last_concealed=a.get('concealedSamples'), **evidence, **stats, **connections)


def read(folder, row):
    result = {k: row[k] for k in ('slot', 'phase', 'block', 'case', 'position', 'arm')}
    try:
        require(folder.name == row['slot'], 'name')
        receipts = {tag: json.loads((folder/(tag+'.json')).read_bytes()) for tag in (
            'id', 'pre', 'browser', 'watch', 'nic', 'post', 'after', 'forward')}
        result.update(validate_session(row, receipts))
    except (OSError, KeyError, TypeError, ValueError, IndexError, ArithmeticError) as exc:
        result['gate'] = 'review'
        safe = ('name', 'fixture', 'live', 'guard', 'watch', 'forward', 'browser', 'media', 'silence',
                'tracks', 'wlan', 'events', 'selected', 'path', 'route', 'deadline', 'frames', 'metadata',
                'window', 'clock', 'edges', 'presented_frames', 'switch', 'duration')
        result['reason'] = str(exc) if str(exc) in safe else 'incomplete'
    return result
