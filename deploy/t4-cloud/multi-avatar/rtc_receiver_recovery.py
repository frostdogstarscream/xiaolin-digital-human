"""Join receiver evidence on the very same frame pairs. No cross-host clocks."""
import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
from statistics import median

from rtc_cadence import Cadence
from rtc_frame_wait import sample, wait
from rtc_lab_audit import require, write_csv
from rtc_receiver_join import audit_receiver, browser, inspect_gaps
from rtc_wlan_audit import audit_radio, radio_timing, usable

WINDOWS = ((400, 2000), (5000, 8000), (15000, 20000))


def proximity(at, bounds, radio):
    """The clock's right offset is the earliest possible wall time."""
    if radio is None:
        return 'not_observed', None
    begin, end, stamps = radio
    lo, hi = at + bounds['right'], at + bounds['left']
    require(begin < end and lo <= hi, 'Bad receiver interval')
    if lo - 1000 < begin or hi + 4000 > end:
        return 'outside_coverage', None
    if not stamps:
        return 'no_notices', None
    # One notification must suffice for all allowed offsets.
    for stamp in stamps:
        if stamp - 4000 <= lo and hi <= stamp + 1000:
            return 'near', stamp - begin
    if any(stamp - 4000 <= hi and lo <= stamp + 1000 for stamp in stamps):
        return 'uncertain', None
    return 'other', None


def span(times, frames, left, right):
    start, stop = bisect_left(times, left), bisect_left(times, right)
    values = [(f['presentation_ms'], w) for f in frames[start:stop]
              if (w := wait(f)) is not None and w >= 0]
    n = len(values)
    if (n * 1000 < 30 * (right - left) or values[0][0] - left > 100
            or right - values[-1][0] > 100):
        return n, None
    return n, median(v for _, v in values)


def windows(frames, times, i, prior, following, segment, last_segment):
    before, event = times[i - 1], times[i]
    n, base = span(times, frames, before - 2000, before)
    history = ('prior_gap' if prior is not None and times[prior] >= before - 2000 else
               'reset_before' if segment > 1 and before - 2000 < times[0] else
               'short_baseline' if base is None else 'ok')
    for left, right in WINDOWS:
        count, target = span(times, frames, event + left, event + right)
        if history != 'ok':
            reason = history
        elif following is not None and times[following - 1] < event + right:
            reason = 'new_gap'
        elif event + right > times[-1] and not last_segment:
            reason = 'reset_after'
        elif target is None:
            reason = 'end' if event + right > times[-1] else 'coverage'
        else:
            reason = 'measured'
        yield dict(start_ms=left, end_ms=right, baseline_n=n, baseline_ms=base,
                   samples=count, wait_ms=target if reason == 'measured' else None,
                   delta_ms=target - base if reason == 'measured' else None, status=reason)


def timeline(frames, observations, bounds, radio=None):
    """Do not join across a reset or treat skipped callbacks as a continuous pair."""
    hist = Cadence()
    segments = []
    for f in frames:
        hist.add(f)
        if not segments or segments[-1][-1]['frame'] >= f['frame']:
            segments.append([])
        segments[-1].append(f)
    events, recovery = [], []
    obs = iter(observations)
    total = Counter(callbacks=len(frames), resets=max(len(segments) - 1, 0))
    for seg, rows in enumerate(segments, 1):
        times = [r['presentation_ms'] for r in rows]
        gaps = []
        for i in range(1, len(rows)):
            step, p, rx, _, a, b = sample(rows[i-1], rows[i])
            total['intervals'] += 1
            total['skipped_pairs'] += step != 1
            total['unknown_rx'] += rx is None
            total['reversed_rx'] += rx is not None and rx < 0
            total['negative_wait'] += any(x is not None and x < 0 for x in (a, b))
            if p > 120 or (rx is not None and rx >= 140):
                gaps.append((i, step, p, rx, a, b))
        for j, (i, step, p, rx, a, b) in enumerate(gaps):
            event = next(obs, None)
            require(event and (event['frame'], event['presentation_ms'], event['present_gap_ms'],
                    event['receive_gap_ms'], event['skipped']) ==
                    (rows[i]['frame'], times[i], p, rx if rx is not None and rx >= 0 else None,
                     step - 1), 'Receiver event differs from original pair')
            reason = ('skipped' if step != 1 else 'missing' if rx is None else
                      'reversed' if rx < 0 else 'negative_wait' if min(a, b) < 0 else
                      'under_220' if rx < 220 else 'primary')
            pair = dict(segment=seg, ordinal=len(events)+1, frame=event['frame'])
            e = dict(**event, segment=seg, ordinal=pair['ordinal'], group=reason,
                     before_ms=a, after_ms=b, over120=int(p > 120))
            events.append(e)
            if reason != 'primary':
                continue
            total['primary'] += 1
            total['long_primary'] += p > 120
            group, notice = proximity(rows[i]['received_ms'], bounds, radio)
            e.update(rank=total['primary'], notice=group, notice_ms=notice)
            previous = gaps[j-1][0] if j else None
            following = gaps[j+1][0] if j+1 < len(gaps) else None
            recovery.extend(dict(**pair, **w) for w in windows(
                rows, times, i, previous, following, seg, seg == len(segments)))
    require(next(obs, None) is None, 'Extra receiver event')
    require(total['intervals'] + total['resets'] == max(len(frames)-1, 0), 'Pair coverage')
    counters = 'callbacks resets intervals skipped_pairs unknown_rx reversed_rx negative_wait primary long_primary'
    return {key: total[key] for key in counters.split()}, events, recovery

def eligibility(run, plan, stats, radio):
    if (plan.get('required_route') != 'direct_udp' or run.get('status') != 'ok'
            or run.get('parallel') != 0 or not run.get('released') or run.get('overflow') != 0
            or run.get('entry') != 6445 or run.get('model') != 'qwen-audio-3.1-realtime-flash'
            or stats.get('restart') != 0 or not stats.get('trial_idle') or not stats.get('live_idle')):
        return 'session_review'
    if (run.get('route_ok') != 1 or run.get('route_before') != 12 or run.get('route_after') != 12
            or run.get('peer_stable') != 1 or run.get('ice') != 'prflx' or run.get('relay')
            or run.get('protocol') != 'udp'):
        return 'route_review'
    if plan['period_ms'] != '50':
        return 'coarse_control'
    if run.get('nic_verdict') != 'measured' or (radio and run.get('radio_verdict') != 'measured'):
        return 'timing_review'
    return 'inspect'


def evaluate(source, slots):
    """Run the original experiment audits first. No data are read from other trials."""
    if not slots or slots[0]['slot'] not in ('Z01', 'V00'):
        raise ValueError('Expected a registered Z or V series')
    radio = slots[0]['slot'] == 'V00'
    prefix, start, limit = ('V', 0, 4) if radio else ('Z', 1, 13)
    require(len(slots) <= limit and all(p['slot'] == f'{prefix}{n:02d}' for n, p in
                                        enumerate(slots, start)), 'Invalid registration order')
    data = (audit_radio if radio else audit_receiver)(source, slots)
    records = [json.loads(line) for line in (source/'ab.jsonl').read_bytes().splitlines()]
    groups = defaultdict(list)
    for f in data['frames']:
        groups[f['run']].append(f)
    reports = dict(coverage=[], pairs=[], recovery=[])
    for p, r, w in zip(slots, data['runs'], records, strict=True):
        key = dict(slot=p['slot'], run=r['run'])
        outcome = eligibility(r, p, w.get('stats') or {}, radio)
        audit = dict(**key, outcome=outcome, arm=p['arm'], interval_ms=p['period_ms'],
                     frames=r['frames'], freezes=r.get('freezes'), freeze_ms=r.get('freeze_ms'))
        reports['coverage'].append(audit)
        if outcome != 'inspect':
            continue
        record = json.loads((source/(w['key']+'-nic.json')).read_bytes())
        rows = groups[r['run']]
        require(record['run'] == r['run'] and len(rows) == r['frames'] > 0, 'Frame coverage')
        totals, gaps, _ = inspect_gaps(rows, record['device'], record['browser'], 50)
        if not usable(totals):
            audit.update(outcome='coverage_review')
            continue
        trace = None
        if radio:
            notices = record['wireless']
            begin, end = notices['begin'][0], notices['end'][0]
            stamps = [begin + e['elapsed_ms'] for e in radio_timing(notices, record['device'])
                      if e['code'] in (7, 8, 26)]
            trace = (begin, end, stamps)
        counts, events, follow = timeline(rows, gaps, browser(record['browser']), trace)
        audit.update(outcome='measured', **counts, **totals)
        reports['pairs'].extend(dict(**key, **row) for row in events)
        reports['recovery'].extend(dict(**key, **row) for row in follow)
    return data, reports


def save(reports, destination):
    destination.mkdir(parents=True, exist_ok=False)
    for name, rows in reports.items():
        if rows:
            write_csv(destination / (name + '.csv'), rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('locked', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    with args.locked.open(encoding='utf-8-sig', newline='') as f:
        plans = list(csv.DictReader(f))
    _, reports = evaluate(args.source, plans)
    save(reports, args.destination)
    print(dict(Counter(r['outcome'] for r in reports['coverage'])))
