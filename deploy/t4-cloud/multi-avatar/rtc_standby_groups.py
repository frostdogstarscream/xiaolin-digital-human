"""Re-audit B4.149 closed trials and compare only complete N / G blocks.

No browser or model is run. Paths in this module refer to preserved local records.
Do not publish records or offer/session identifiers with the numeric summaries.
"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from statistics import median

from rtc_standby_audit import PLAN, integer, read, require, schedule


PIN = '6ae334c3d14bc7d2320b542e771f614064fa45acaab1aa6fb0c6776a72092430'
BASIC = ('slot', 'phase', 'block', 'position', 'case', 'arm')
# Whitelist, including numeric counts only from the guard and NIC record.
PUBLIC = BASIC + tuple("""
gate reason route outcome transitions checks accepted initial_missing refreshed recovered held
proof_gap_ms max_age_ms connecting_ms checked_ms close_ms next_offer_ms new_frame_ms restored_ms
first_initial first_reads first_wait_ms next_initial next_reads next_wait_ms
old_frames old_hz old_max_gap_ms old_age_ms reopen_ms negotiate_ms first_frame_ms
duration_ms callbacks missed_callbacks presented callback_fps window_fps steady_fps
gap_p95_ms max_gap_ms stall_count stall_ms steady_stalls steady_stall_ms switch_gap_ms
last_decoded last_dropped last_freezes last_freeze_ms last_concealed
width height listening mic_bytes control_errors model_attempts external_tcp turn_tcp_attempts watch_samples
""".split())
COUNT = ('checks', 'initial_missing', 'refreshed', 'recovered', 'held', 'accepted',
         'transitions', 'stall_count', 'stall_ms', 'steady_stalls', 'steady_stall_ms',
         'last_freezes', 'last_freeze_ms', 'last_dropped', 'last_concealed')
TIMES = ('close_ms', 'next_offer_ms', 'new_frame_ms', 'restored_ms', 'old_hz', 'old_age_ms',
         'reopen_ms', 'negotiate_ms', 'first_frame_ms', 'callback_fps', 'window_fps',
         'steady_fps', 'switch_gap_ms', 'max_gap_ms', 'gap_p95_ms')


def timing(report):
    # Same Web performance clock. frameMs is the readiness callback, NOT
    # presentationTime. A terminal TCP fallback includes its failed attempt.
    peers = [e for e in report['events'] if not e.get('probe') and e.get('frameMs') is not None]
    if len(peers) == 1:
        return {}
    old, new = peers
    close, attempt, connected, first = (old['closedMs'], new['ms'], new['readyMs'], new['frameMs'])
    require(all(integer(t) for t in (close, attempt, connected, first))
            and old['frameMs'] <= close <= attempt <= connected <= first, 'timing')
    result = dict(reopen_ms=attempt-close, negotiate_ms=connected-attempt, first_frame_ms=first-connected)
    # Last two seconds on the OLD peer only. Always retain the final quiet tail.
    frames = [r for r in report['frames'] if max(old['frameMs'], close-2000) <= r[1] <= close]
    result['old_frames'] = len(frames)
    if frames:
        result['old_age_ms'] = close - frames[-1][1]
    if close-old['frameMs'] >= 2000:
        times = [close-2000] + [r[1] for r in frames] + [close]
        result['old_max_gap_ms'] = max(b-a for a, b in zip(times, times[1:]))
        if len(frames) > 1:
            result['old_hz'] = (frames[-1][0] - frames[0][0])/2
    return result


def content(folder, name):
    return json.loads((folder/(name+'.json')).read_bytes())


def seals(source):
    data = (source/'pinned.json').read_bytes()
    require(hashlib.sha256(data).hexdigest() == PIN, 'pin')
    pins = json.loads(data)
    require(pins['plan'] == PLAN and
            hashlib.sha256((source/'observe.cjs').read_bytes()).hexdigest() == pins['harness'], 'harness')
    return pins


def evaluate(source, row, pins):
    root = source / row['slot']
    base = {k: row[k] for k in BASIC}
    if not root.exists():
        return dict(base, gate='missing')
    group = row['slot'][1]
    measured = read(root, row)
    if measured['gate'] != 'measured':
        return measured
    try:
        start, nic = content(root, 'id'), content(root, 'nic')
        require(start['driver'] == pins['driver'] and start['fixture'] == pins['fixtures'][group]
                and start['remote'] == pins['remote'][group] and nic['edge'] == pins['edge']
                and start['turn_mode'] == 'media-only-v2'
                and start['mode'] == ('b4proof' if group == 'G' else
                                      ('b4outage' if row['arm'] == 'B' else 'b4upgrade')), 'identity')
        require(content(root, 'line') == measured, 'line')
        report = content(root, 'browser')['report']
        require(report['serverMatch'] is True and
                (measured['route'] == 'direct' or report['turnMatch'] is True), 'endpoint')
        extra = timing(report)
        require(measured['transitions'] == int(bool(extra)), 'transitions')
        if measured.get('close_ms') is not None:
            require(extra['reopen_ms'] == measured['next_offer_ms'] and
                    measured['new_frame_ms'] == measured['close_ms'] + extra['reopen_ms']
                    + extra['negotiate_ms'] + extra['first_frame_ms'], 'timing')
    except (KeyError, OSError, ValueError, TypeError, IndexError, ArithmeticError) as exc:
        allowed = ('identity', 'line', 'timing', 'transitions', 'endpoint')
        return dict(base, gate='review', reason=str(exc) if str(exc) in allowed else 'incomplete')
    return {key: value for key, value in {**measured, **extra}.items() if key in PUBLIC}


def summarize(block):
    require(len(block) == 4 and len({(r['case'], r['block']) for r in block}) == 1 and
            set(r['phase'] for r in block) == {'main'} and
            [r['position'] for r in block] == list('1234'), 'block')
    order = ''.join(r['arm'] for r in block)
    require(order in ('ABBA', 'BAAB') and len({r['slot'] for r in block}) == 4, 'order')
    miss = [r['slot'] for r in block if r['gate'] != 'measured']
    answer = dict(block=block[0]['block'], case=block[0]['case'], order=order,
                  complete=int(not miss), excluded=' '.join(miss))
    if miss:
        return answer
    for arm in 'AB':
        rows = [r for r in block if r['arm'] == arm]
        converted = [r for r in rows if r['transitions']]
        # A retained peer is a valid observation, never a successful recovery
        # or a 0 ms handoff. Omit its switch times from conditional medians.
        success = [r for r in converted if r['outcome'] == 'as_planned' and
                   r['case'] in ('direct', 'recover')]
        answer.update({arm+'_routes': ' '.join(r['route'] for r in rows),
                       arm+'_unverified': sum(r['outcome'] == 'retained_unverified' for r in rows),
                       arm+'_upgraded': len(success),
                       arm+'_rollback': sum(r['case'] == 'rollback' for r in converted),
                       arm+'_unexpected_blink': sum(r['case'] == 'blink' for r in converted)})
        for field in COUNT:
            values = [r.get(field) for r in rows]
            if None not in values:
                answer[arm+'_'+field] = sum(values)
        for field in TIMES:
            group = converted if field in ('switch_gap_ms', 'reopen_ms', 'negotiate_ms',
                                           'first_frame_ms', 'old_hz', 'old_age_ms') else rows
            values = [r.get(field) for r in group]
            if values and None not in values:
                if field == 'switch_gap_ms' and min(values) == 0:
                    continue
                answer[arm+'_'+field] = round(median(values), 4)
    return answer


def export(source, plan, target):
    pins = seals(source)
    all_rows, groups = [], []
    for group in ('N', 'G'):
        expected = schedule(plan, group)
        folders = {p.name for p in source.glob('R'+group+'*') if p.is_dir()}
        require(folders <= {r['slot'] for r in expected}, 'extra')
        rows = [evaluate(source, r, pins) for r in expected]
        main = [r for r in rows if r['phase'] == 'main']
        groups.extend(summarize(main[i:i+4]) for i in range(0, len(main), 4))
        all_rows.extend(rows)
    target.mkdir(parents=True, exist_ok=False)
    for name, rows, fields in [('runs', all_rows, PUBLIC), ('groups', groups, list(dict.fromkeys(
            k for r in groups for k in r)))]:
        with (target/(name+'.csv')).open('x', encoding='utf-8', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=fields, lineterminator='\n')
            writer.writeheader()
            writer.writerows(rows)
    return all_rows, groups


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('plan', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    runs, groups = export(args.source, args.plan, args.destination)
    print('measured', sum(r['gate']=='measured' for r in runs), 'of', len(runs),
          'complete blocks', sum(b['complete'] for b in groups), 'of', len(groups))
