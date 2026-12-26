"""Read-only scoring for the isolated, fixed-phrase media comparison."""
import csv
import hashlib
import json

from rtc_speech_audit import decode
from rtc_standby_audit import require, integer, presentation
from rtc_standby_fixture import clean
from rtc_standby_turn import confirm


PLAN = 'b039657d7602b63f28888a8dae73024f36f883e56cce0d8b2f06508f9878a663'
FIXTURES = {
    'A': '98363d01768dfeca7fb80bcf484dfcaa76906b51efacfbcb72fdde375e8bc8aa',
    'B': 'f9dee95af7ed6a55c464e88735d813c8c091c9dc1dec6f957e44a94104cdf760',
}


def schedule(path):
    require(hashlib.sha256(path.read_bytes()).hexdigest() == PLAN, 'schedule')
    with path.open(encoding='utf8') as stream:
        rows = list(csv.DictReader(stream))
    require(len(rows) == 30 and all(
        x['slot'] == f'Y{i:03}' and x['arm'] in FIXTURES and x['model'] == 'none'
        and x['cycles'] == '6' and x['route'] in ('direct', 'udp', 'tcp')
        and x['status'] == 'locked' for i, x in enumerate(rows)), 'scope')
    return rows


def measure(result, row, received):
    require(result['stage'] == 'complete' and result['errors'] == result['refused'] == 0, 'browser')
    start, stop = result['initial'], result['report']
    for r in (start, stop):
        require(all(r[k] is True for k in ('visible', 'idle', 'endpoint', 'connected'))
                and r['route'] == row['route'] and r['width'] == 1080 and r['height'] == 1920
                and r['overflow'] == 0, 'route')
        require(all(integer(r['counters'][k], 0, 0) for k in ('text', 'model', 'failures'))
                and r['counters']['mic'] == 1, 'silence')
        v, a = r['video'], r['audio']
        require(v['codec'] == 'video/h264' and a['codec'] == 'audio/opus'
                and v['frameWidth'] == 1080 and v['frameHeight'] == 1920, 'codec')
        require(integer(v['framesDecoded'], 1) and integer(v['bytesReceived'], 1)
                and integer(a['bytesReceived'], 1), 'received')
    require(received >= stop['video']['bytesReceived'] + stop['audio']['bytesReceived'], 'wlan')
    end = result['end']
    require(end['same'] is True and end['queue'] == 0 and integer(end['sent'], 1, 1)
            and end['samples'] == 295032 and integer(end['enqueueUs'], 0), 'injection')
    window = result['windowMs']
    begin, finish = window['start'], window['end']
    require(integer(begin) and integer(finish, begin + 21000, begin + 22200)
            and stop['frames'][:len(start['frames'])] == start['frames']
            and start['frames'][-1][1] < begin, 'bounds')
    # Same page, same peer. Exclude all frames before sending the trigger.
    selected = [f for f in stop['frames'] if begin <= f[1] <= finish]
    stats = presentation(selected, [dict(frameMs=begin, questionsMs=finish)])
    speech, parts, windows = decode(result['decoded'], False)
    require(len(windows) == 300 and len(parts) == 6, 'opportunities')
    delta = {}
    for track, fields in (('video', ['framesDecoded', 'framesDropped', 'bytesReceived',
                                     'freezeCount', 'freezeMs', 'packetsLost']),
                          ('audio', ['bytesReceived', 'totalSamplesReceived', 'concealedSamples',
                                     'silentConcealedSamples', 'packetsLost'])):
        for key in fields:
            before = start[track][key]
            after = stop[track][key]
            require(type(before) is type(after) is int and
                    (key == 'packetsLost' or after >= before >= 0), 'receiver')
            delta[track+'_'+key] = after - before
    require(delta['audio_totalSamplesReceived'] > 0 and delta['video_framesDecoded'] > 0, 'stopped')
    return (dict(**stats, **speech, **delta, enqueue_us=end['enqueueUs'],
                 elapsed_ms=finish-begin, gateway_samples=end['samples'],
                 matched_heads=sum(x['head'] for x in parts), matched_tails=sum(x['tail'] for x in parts)),
            parts, windows)


def read(path, row):
    def get(tag):
        return json.loads((path/(tag+'.json')).read_bytes())
    outcome = {k:row[k] for k in ('slot', 'phase', 'group', 'position', 'route', 'arm', 'build')}
    try:
        init, post = get('id'), get('after')
        require(init['slot'] == path.name == row['slot'], 'identity')
        connections = confirm(init, get('pre'), get('post'), row['arm'], FIXTURES[row['arm']])
        for live in (init['site'], post['site']):
            require(live['site'] == init['site']['site'] and live['site idle'] is True and live['env'] is True
                    and live['tests'] == live['restarts'] == 0 and live['gpu'].startswith('0, Tesla T4,'), 'live')
        for tag in ('pre', 'post'):
            h = get(tag)
            require(h['provider'] is False and clean(h['guarded']) and h['trial_idle'] is True
                    and h['fps'] == 50 and h['site_ok'] is True and h['gpu'][0] == h['restart'] == 0
                    and h['render_ok'] is True and h['default'] is True, 'guard')
            card = h['card']
            require(card['blocked'] == 0 and card['sent'] == (tag == 'post')
                    and card['samples'] == (295032 if tag == 'post' else 0), 'count')
        f, watch, n = get('forward'), get('watch'), get('nic')
        require(f['opened'] == f['closed'] > 0 and f['active'] == f['pending'] == f['opening_failed'] == 0, 'forward')
        require(watch['safe'] is True and watch['busy'] is watch['parallel'] is False
                and integer(watch['signals'], 3) and watch['signals'] * 2.5 >= watch['elapsed'] > 0, 'watch')
        require(n['before'] == n['after'] == 12 and n['exitCode'] == 0 and integer(n['bytes'], 1), 'interface')
        data, parts, windows = measure(get('browser'), row, n['bytes'])
        outcome.update(gate='measured', wlan_bytes=n['bytes'], model_attempts=0, external_tcp=0, **data, **connections)
        return outcome, parts, windows
    except (OSError, ValueError, KeyError, IndexError, TypeError, ArithmeticError) as exc:
        labels = ('browser', 'route', 'silence', 'codec', 'received', 'wlan', 'injection', 'bounds', 'identity', 'fixture',
                  'opportunities', 'receiver', 'stopped', 'live', 'guard', 'count', 'forward', 'watch', 'interface')
        return dict(outcome, gate='review', issue=str(exc) if str(exc) in labels else 'incomplete'), [], []


def sufficient(data):
    """Eligibility is separate from comparing measured media quality."""
    return (data['gate'] == 'measured' and abs(data['tap_drift_ms']) <= 80
            and (data['phase'] != 'pilot' or data['route'] != 'direct' or
                 data['intact_heads'] == data['intact_tails'] == 6 and data['unmatched'] <= 12))
