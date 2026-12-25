"""Reconcile RTC clip roles, interruption counters and both sides of the audio clock.

An input-shape regex built for the three short prompts cannot grade the long
introduction. Never infer an omitted clip or align a partial array by position.
No prompt, transcript, model output or sound is copied to these tables.
"""
from collections import Counter
from math import isfinite
from pathlib import Path
import argparse
import csv
import json

from rtc_lab_audit import require, write_csv
from rtc_voice_experiment import audit

SHORT = ('year', 'team', 'listen')
FOLLOW = {'barge': ('team', 'team', 'team'),
          'edge': ('team', 'year', 'team'),
          'phrases': ('team', 'year', 'team', 'team')}
EDGE_DELAYS = (105, 160, 145)


def sequence(mode):
    """Return the expected result labels separately from the heard replies."""
    if mode not in (*FOLLOW, 'ordinary', 'idle', 'reconnect', 'onset',
                    'relay', 'relay_tcp', 'calibrated', 'calibrated_rate', 'dialogue', 'long'):
        raise ValueError('Unknown voice scenario')
    labels = ['wake', *SHORT]
    roles = [('standard', name) for name in SHORT]
    if mode == 'long':
        labels.append('long')
        roles.append(('manual', 'long'))
    if mode == 'dialogue':
        # Four interrupted introductions produce four follow-ups. In the last
        # three pairs one command covers both the stop and the new question.
        labels.extend(('stop', 'team', 'ask', 'wakeask', 'joint', 'talk3', 'bye', 'wake', 'team'))
        for name in ('team', 'team', 'year', 'team'):
            roles.extend((('interrupted', 'intro'), ('followup', name)))
        roles.extend((('standard', 'year'), ('manual', 'bye'), ('after_idle', 'team')))
    if mode in ('ordinary', 'idle'):
        if mode == 'idle':
            labels.append('wake')
        labels.extend(SHORT)
        roles.extend(('after_idle' if mode == 'idle' else 'standard', name) for name in SHORT)
    for i, name in enumerate(FOLLOW.get(mode, ())):
        if mode == 'edge':
            labels.extend(('stop', name))
        elif mode == 'phrases':
            labels.append('wakeask' if i == 1 else 'ask')
        else:
            labels.append(name)
        roles.extend((('interrupted', 'intro'), ('followup', name)))
    return labels, roles


def number(x):
    return type(x) in (int, float) and isfinite(x) and x >= 0


def all_times(items, n):
    return isinstance(items, list) and len(items) == n and all(number(v) for v in items)


def reconcile(mode, r, voice):
    labels, roles = sequence(mode)
    n, wakes = len(roles), labels.count('wake')
    interrupts = sum(role == 'followup' for role, _ in roles)
    probe = r.get('probe') or {}
    require(r.get('passed') == labels, 'clip_order')
    require(r.get('meteredPlays') == n + wakes and r.get('meteredVoice') == n
            and r.get('remoteAudio') == n and r.get('timingGaps') == []
            and r.get('shortInputs') == [], 'audio_coverage')
    require(probe.get('wakeChecks') == wakes and all_times(probe.get('wakeMs'), wakes)
            and len(probe.get('wakeTrace') or []) == wakes, 'wake_coverage')
    require(all_times(r.get('interruptMs'), interrupts)
            and all_times(probe.get('residualMs'), interrupts), 'interrupt_coverage')
    require(all(isinstance(items, list) and len(items) == n for items in
                (r.get('turns'), r.get('input'), r.get('parts'), r.get('shapes'), voice)),
            'turn_coverage')
    if mode == 'reconnect':
        require(number(r.get('reconnectMs')) and r['reconnectMs'] > 0, 'reconnect_coverage')
    if mode == 'idle':
        periods = r.get('idleChecks') or []
        require(len(periods) == 1 and number(periods[0].get('seconds'))
                and periods[0]['seconds'] >= 47, 'idle_coverage')
    if mode == 'edge':
        require(all_times(r.get('clipDelaysMs'), interrupts)
                and all_times(r.get('afterStopMs'), interrupts), 'followup_coverage')
    if mode == 'phrases':
        require(type(r.get('omittedPrefix')) is int and 0 <= r['omittedPrefix'] <= interrupts,
                'missing_prefix_count')
    events = []
    for idx, (role, clip) in enumerate(roles):
        t, shape, v = r['turns'][idx], r['shapes'][idx], voice[idx]
        require(v.get('index') == idx + 1 and v.get('playback') == 'playing'
                and v.get('requests') == 'first_pcm' and number(t.get('firstMs'))
                and v.get('tail_to_reply_ms') == t['firstMs'] and t['firstMs'] > 0,
                'clock_order')
        require(isinstance(r['input'][idx], dict) and number(r['input'][idx].get('sendMs')),
                'input_timestamp')
        a, b, c = (v.get(k) for k in ('created_arrival_ms', 'pcm_arrival_ms', 'pcm_to_play_ms'))
        require(all(number(x) for x in (a, b, c, t.get('asrMs'), t.get('browserMs')))
                and a <= b, 'stage_timing')
        entry = dict(turn=idx+1, role=role, clip=clip, first_ms=t['firstMs'],
                     tail_to_stop_ms=t['asrMs'], stop_to_created_ms=a,
                     created_to_pcm_ms=round(b-a, 3), pcm_to_play_ms=c,
                     notice_to_sound_ms=t['browserMs'],
                     remainder_ms=round(t['firstMs']-t['asrMs']-b-c-t['browserMs'], 3))
        if role != 'interrupted':
            require(isinstance(shape, dict) and type(shape.get('n')) is int and shape['n'] >= 0,
                    'missing_shape')
            # Long and goodbye clips have no validated short-prompt rule.
            entry.update(shape_ok=int(role != 'manual' and shape.get('part') == clip
                                      and shape.get('head') is True
                         and shape.get('tail') is True and shape.get('open') is False),
                         characters=shape['n'])
        if role == 'followup':
            j = (idx-4)//2
            entry.update(interruption=j+1, command_to_notice_ms=r['interruptMs'][j],
                         last_meter_after_notice_ms=probe['residualMs'][j])
            if mode == 'edge':
                require(r['afterStopMs'][j] == t['firstMs'], 'followup_order')
                entry.update(planned_delay_ms=EDGE_DELAYS[j], clip_delay_ms=r['clipDelaysMs'][j])
        events.append(entry)
    return events


def analyze(attempts, tables):
    coverage, details = [], []
    require(len(tables['runs']) == len(attempts) == len(tables['checks']), 'Missing trials')
    for w, row, check in zip(attempts, tables['runs'], tables['checks'], strict=True):
        mode = row['mode']
        require(w['mode'] == mode and row['run'] == check['run'] == w['key'] + '-' + mode
                and row['slot'] == check['slot'], 'Crossed trial evidence')
        key = dict(slot=row['slot'], run=row['run'], mode=mode, arm=row['arm'])
        summary = dict(**key, outcome='unverified', expected=len(sequence(mode)[1]))
        coverage.append(summary)
        if row['status'] != 'ok' or check['reason'] or row.get('integration', 'measured') != 'measured':
            summary['outcome'] = 'original_review'
            continue
        r = w['result']
        try:
            events = reconcile(mode, r, w['stats']['voice']['rows'])
        except ValueError as exc:
            summary['outcome'] = str(exc)
            continue
        counts = Counter(e['shape_ok'] for e in events if 'shape_ok' in e)
        summary.update(outcome='shape_review' if counts[0] else 'aligned',
                       measured=len(events), verified_shapes=counts[1], shape_review=counts[0],
                       intros=sum(e['role'] == 'interrupted' for e in events),
                       wakes=r['probe']['wakeChecks'], reconnect_ms=r.get('reconnectMs'),
                       omitted_prefix=r.get('omittedPrefix') if mode == 'phrases' else None)
        details.extend(dict(**key, **event) for event in events)
    return coverage, details


def export(source, tables, destination):
    attempts = [json.loads(line) for line in (source/'ab.jsonl').read_bytes().splitlines()]
    coverage, details = analyze(attempts, tables)
    destination.mkdir(parents=True, exist_ok=False)
    write_csv(destination/'coverage.csv', coverage)
    if details:
        write_csv(destination/'roles.csv', details)
    return coverage, details


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('source', type=Path)
    cli.add_argument('destination', type=Path)
    cli.add_argument('plans', type=Path, nargs='+')
    args = cli.parse_args()
    slots = []
    for path in args.plans:
        with path.open(encoding='utf-8-sig', newline='') as stream:
            slots.extend(csv.DictReader(stream))
    rows, _ = export(args.source, audit(args.source, slots, 'WLAN'), args.destination)
    print(dict(Counter(r['outcome'] for r in rows)))
