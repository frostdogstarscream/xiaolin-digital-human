"""Describe recovery of sender/receiver packet-count differences on audited loopbacks.

This is a secondary, descriptive read of three numeric tables. A low gap does
not establish that either playout buffer has drained. Do not subtract clocks.
"""
import csv
import math
from collections import Counter
from pathlib import Path
from statistics import median

import rtc_history_audit
import rtc_repair_audit
import rtc_start_queue_audit

from rtc_lab_audit import require, write_csv
from rtc_repair_series import specification

SERIES = {'budget': rtc_repair_audit.RECIPE, 'history': rtc_history_audit.RECIPE,
          'startup': rtc_start_queue_audit.RECIPE}
FLOOR = 3
HIGH_MS = 240


def recovery(gaps, ms):
    """Two successive low endpoints confirm a return. Preserve right censoring."""
    require(len(gaps) == len(ms) >= 2 and ms[0] == 0 and
            all(type(v) is int and v >= 0 for v in [*gaps, *ms]) and
            all(500 <= t - s <= 1500 for s, t in zip(ms, ms[1:])), 'gap series')
    starts, ends = [], []
    pending = False
    first_five = total = 0
    for i, v in enumerate(gaps):
        if i:
            # Trapezoid on the observed differences above the reference floor.
            area = (max(0, v - FLOOR) + max(0, gaps[i-1] - FLOOR)) * (ms[i] - ms[i-1])
            total += area
            if i <= 5:
                first_five += area
        if v > FLOOR:
            if not pending:
                starts.append(i)
                pending = True
        elif pending and gaps[i-1] <= FLOOR:
            ends.append(i)
            pending = False
    return dict(initial=gaps[0], peak=max(gaps), peak_second=gaps.index(max(gaps)),
                final=gaps[-1], elevated=sum(x > FLOOR for x in gaps),
                first_high=starts[0] if starts else None,
                confirmed=ends[0] if ends else None,
                to_confirm_ms=ms[ends[0]] - ms[starts[0]] if ends else None,
                recurrences=max(len(starts) - 1, 0), censored=int(pending),
                status='ordinary' if not starts else 'open' if pending else 'closed',
                early_packet_s=first_five/2000, later_packet_s=(total-first_five)/2000,
                total_packet_s=total/2000)


def natural(v):
    require(type(v) is str and v.isascii() and v.isdecimal() and str(int(v)) == v, 'counter')
    return int(v)


def measure(v):
    val = float(v)
    require(math.isfinite(val) and val >= 0, 'measurement')
    return val


def inspect(run, seconds, audio):
    require(len(seconds) == len(audio) == 21, 'missing windows')
    gaps, stamps, details = [], [], []
    before = dict(concealed=0, received=0, sent=0, rx=0, emitted=0, delay=0, freezes=0, frozen=0)
    loss = False
    for i, (s, a) in enumerate(zip(seconds, audio, strict=True)):
        require(s['slot'] == a['slot'] == run['slot'] and
                s['second'] == a['second'] == str(i) and
                s['at_ms'] == a['elapsed_ms'], 'misaligned samples')
        t = natural(s['at_ms'])
        step = t - stamps[-1] if stamps else 0
        require((a['interval_ms'] == str(step) if i else a['interval_ms'] == '')
                and abs(t - 1000*i) <= 300, 'sample time')
        sent, gap = natural(s['audio_tx']), natural(a['packet_delta'])
        row = dict(sent=sent, rx=sent-gap, received=natural(s['audio_received']),
                   concealed=natural(s['audio_concealed']), emitted=natural(s['video_emitted']),
                   delay=measure(s['video_delay_s']), freezes=natural(s['freeze_count']),
                   frozen=natural(s['frozen_ms']))
        delta = {k: v-before[k] for k, v in row.items()}
        require(min(delta.values()) >= 0 and delta['received'] == natural(a['received'])
                and delta['concealed'] == natural(a['concealed']) <= delta['received']
                and delta['concealed'] == natural(a['silent']) + natural(a['other']),
                'counter mismatch')
        require((a['buffer_ms'] != '') == (natural(a['emitted']) > 0), 'missing audio delay')
        ams = measure(a['buffer_ms']) if a['buffer_ms'] else None
        vms = round(1000*delta['delay']/delta['emitted'], 3) if delta['emitted'] else None
        loss = loss or s['audio_loss'] != '0'
        details.append(dict(packet_delta=gap, video_ms=vms, audio_ms=ams,
                            frozen=delta['frozen'], concealed=delta['concealed']))
        gaps.append(gap)
        stamps.append(t)
        before = row
    require(before['frozen'] == natural(run['frozen_ms']) and
            before['freezes'] == natural(run['freezes']) and
            round(before['concealed']/48, 2) == measure(run['concealed_ms']) and
            seconds[-1]['audio_loss'] == run['loss_audio'], 'run mismatch')
    if loss:
        return {'status': 'audio_loss'}
    summary = recovery(gaps, stamps)
    # Both endpoints at or below the floor, no carry-over of a prior mean.
    low = [x for i, x in enumerate(details) if i and max(gaps[i-1:i+1]) <= FLOOR]
    summary['low_windows'] = len(low)
    for kind in ('audio', 'video'):
        vals = [w[kind+'_ms'] for w in low if w[kind+'_ms'] is not None]
        summary['low_'+kind] = len(vals)
        summary['still_high_'+kind] = sum(x > HIGH_MS for x in vals)
    summary.update(low_concealed_ms=round(sum(x['concealed'] for x in low)/48, 2),
                   low_frozen_ms=sum(x['frozen'] for x in low),
                   first5_concealed_ms=round(sum(x['concealed'] for x in details[1:6])/48, 2),
                   first5_frozen_ms=sum(x['frozen'] for x in details[1:6]))
    return summary


def read(path):
    with path.open(encoding='utf8', newline='') as src:
        data = csv.DictReader(src)
        require(data.fieldnames and len(data.fieldnames) == len(set(data.fieldnames)), 'header')
        rows = list(data)
        require(all(None not in r and None not in r.values() for r in rows), 'wrong cells')
        return rows


def audit(study, root, dest):
    plan = specification(study)[2]()
    runs, seconds, windows = (read(root/(name+'.csv')) for name in ('runs','seconds','intervals'))
    require(len(plan) == len(runs) and len(seconds) == len(windows), 'incomplete schedule')
    records, pos = [], 0
    for item, run in zip(plan, runs, strict=True):
        state = run['state']
        require(item.items() <= run.items() and run['recipe'] == SERIES[study] and
                state in ('failed','invalid','partial','measured'), 'registration')
        row = dict(item, state=state, status='not_measured')
        if state in ('partial', 'measured'):
            row.update(inspect(run, seconds[pos:pos+21], windows[pos:pos+21]))
            pos += 21
        records.append(row)
    require(pos == len(seconds), 'extra windows')
    totals = []
    for mode in sorted(set(item['mode'] for item in plan)):
        block = [x for x in records if x['group'] != '0' and x['mode'] == mode]
        if not block:
            continue
        test = [x for x in block if x['state'] == 'measured' and 'peak' in x]
        counts = Counter(x['status'] for x in test)
        confirmed = [x['to_confirm_ms'] for x in test if x['confirmed'] is not None]
        sums = {key:sum(x[key] for x in test) for key in
                ('low_windows','low_audio','low_video','still_high_audio','still_high_video')}
        totals.append(dict(mode=mode, scheduled=len(block), eligible=len(test),
                           ordinary=counts['ordinary'], closed=counts['closed'], open=counts['open'],
                           ever_returned=len(confirmed), returned_then_high=sum(x['recurrences']>0 for x in test),
                           confirmed_ms=median(confirmed) if confirmed else None,
                           median_peak=median(x['peak'] for x in test) if test else None,
                           median_packet_s=median(x['total_packet_s'] for x in test) if test else None, **sums))
    dest.mkdir(exist_ok=False)
    write_csv(dest/'recovery.csv', records)
    write_csv(dest/'totals.csv', totals)
    return records, totals


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('study', choices=SERIES)
    parser.add_argument('input', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    audit(args.study, args.input, args.output)
