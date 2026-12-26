"""Re-evaluate locked Edge timing reports without loading audio or an avatar."""
import csv
import json
from pathlib import Path
import re
import subprocess

import rtc_entry_pacing as pacing

GROUPS = ('probe', 'edges', 'main')
SCORER = """
const {plan,assess}=require('./rtc_queue_loopback.cjs');
let d=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
let expected=plan(d.group);
if(expected.length!==d.rows.length)throw Error('coverage');
console.log(JSON.stringify(expected.map((p,k)=>[p,assess(p,d.rows[k])])));
"""
FIELDS = ('device', 'group', 'index', 'scenario', 'packet_ms', 'period_pct',
          'issues', 'reason', 'ticks', 'delivered', 'frames', 'confirmed_ms',
          'max_queued_ms', 'min_spacing_ms', 'first_lag_ms', 'max_lag_ms',
          'final_lag_ms', 'clips', 'exact_clips', 'first_clip_lag_ms',
          'second_clip_lag_ms', 'cut_ms', 'after_cut', 'last_ms', 'send_calls')
check = pacing.check


def nonnegative(n):
    return type(n) is int and n >= 0


def score(device, group, index, row, expected, issues):
    ms, period, scenario = expected
    check((ms, period, scenario) == (row['ms'], row['period'], row['scenario']), 'position')
    check(row['issues'] == issues, 'verdict')
    ticks, sent = row['ticks'], row['deliveries']
    state = row['state']
    check(all(nonnegative(t) for t in ticks) and ticks == sorted(ticks)
          and len(ticks) <= pacing.DURATION // ms, 'ticks')
    check(all(len(pair) == 2 and all(map(nonnegative, pair))
              and pair[0] == k and k < len(ticks) and pair[1] >= ticks[k]
              for k, pair in enumerate(sent)), 'ordinals')
    check(nonnegative(row['frames']) and nonnegative(row['sendCalls'])
          and nonnegative(state['peak']) and state['peak'] % ms == 0, 'counters')
    check(state['reason'] in ('', 'time', 'owner', 'evidence', 'aged', 'sink',
                              'capacity', 'sequence', 'revoked', 'closed'), 'reason')
    check(row['confirmed'] is None or nonnegative(row['confirmed'])
          and (not sent or row['confirmed'] <= sent[0][1]), 'confirmation')
    check(not sent or row['confirmed'] is not None, 'missing confirmation')
    result = dict(device=device, group=group, index=index, scenario=scenario, packet_ms=ms,
                  period_pct=period, issues='/'.join(issues), reason=state['reason'],
                  ticks=len(ticks), delivered=len(sent), frames=row['frames'],
                  confirmed_ms=row['confirmed'], max_queued_ms=state['peak'],
                  send_calls=row['sendCalls'])
    if sent:
        lag = [t - ticks[i] for i, t in sent]
        result.update(first_lag_ms=lag[0], max_lag_ms=max(lag), final_lag_ms=lag[-1],
                      last_ms=sent[-1][1], min_spacing_ms=min(
                          (b[1]-a[1] for a, b in zip(sent, sent[1:])), default=None))
    before = row['beforeCut']
    cut = row['cut']
    if scenario != 'flow':
        check(nonnegative(cut) and nonnegative(before) and before <= len(sent)
              and all(t <= cut for _, t in sent[:before])
              and all(t >= cut for _, t in sent[before:]), 'cut')
        result.update(cut_ms=cut, after_cut=len(sent)-before)
        return result
    check(cut is None and before is None, 'unexpected intervention')
    # Two worklet messages can arrive in the same rounded millisecond. Use
    # the reference clip's final ordinal to look up its actual callback time.
    control = pacing.segment(ms, pacing.timing(ms, 0, 100))
    check(len(control) == 2, 'reference')
    measured = pacing.segment(ms, [(k, ticks[k], t) for k, t in sent])
    exact = [clip for _, clip in measured] == [clip for _, clip in control]
    result.update(clips=len(measured), exact_clips=int(exact))
    if exact:
        for j, key in enumerate(('first_clip_lag_ms', 'second_clip_lag_ms')):
            k = control[j][0] // ms - 1
            check(sent[k][1] == measured[j][0], 'segment end')
            result[key] = measured[j][0] - ticks[k]
    return result


def review(folder, tag):
    check(tag in ('edge', 'dev'), 'device')
    stopped = False
    version = None
    rows = []
    for group in GROUPS:
        path = folder / f'{tag}-{group}.json'
        if stopped:
            check(not path.exists(), 'unexpected continuation')
            continue
        raw = path.read_bytes()
        d = json.loads(raw)
        check(d['group'] == group and d['blocked'] == 0, 'browser scope')
        check(re.fullmatch(r'\d+(?:\.\d+){3}', d['version'])
              and version in (None, d['version']), 'browser')
        version = d['version']
        scored = json.loads(subprocess.check_output(
            ['node', '-e', SCORER], input=raw, cwd=Path(__file__).parent))
        for i, (expected, issues) in enumerate(scored):
            rows.append(score('4090' if tag == 'edge' else 'dev', group, i,
                              d['rows'][i], expected, issues))
            if issues:
                stopped = True
    return rows


def export(folder, target):
    rows = review(folder, 'dev') + review(folder, 'edge')
    with target.open('x', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    return rows
