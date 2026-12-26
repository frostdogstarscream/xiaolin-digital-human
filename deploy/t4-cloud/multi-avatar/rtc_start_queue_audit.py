"""Verify the first-interval hint separately from REMB and delivered quality."""
from statistics import mean, median

import rtc_history_audit as history
import rtc_repair_audit as repair
from rtc_first_interval import START, signal
from rtc_lab_audit import count, number, require, write_csv
from rtc_queue_card import COUNT, MAX_BYTES, selected
from rtc_repair_series import specification
from rtc_start_queue import LIFETIME, PROBES, anchor, plan, provisional_bps

RECIPE = '4a26e419bc926742c00fc26862453f72de6486ee124d748950d49ab8a04aa6c2'
FIELDS = ('psnr', 'ssim', 'center', 'center_ssim', 'uv')
BASE = {'i', 'size', 'rate', 'key'}
SECTIONS = (('before', 0, 50), ('first', 50, 100), ('second', 100, 150),
            ('third', 150, 200), ('later', 200, COUNT))


def pictures(rows):
    require(type(rows) is list and len(rows) == COUNT, 'incomplete card')
    for i, frame in enumerate(rows):
        require(set(frame) == (BASE | set(FIELDS) if selected(i) else BASE)
                and all(count(frame[k]) for k in BASE) and frame['i'] == i
                and 0 < frame['size'] <= MAX_BYTES and frame['key'] <= 1
                and 0 < frame['rate'] <= 12_000_000, 'card frame')
        if selected(i):
            require(all(number(frame[k]) for k in FIELDS)
                    and 0 < frame['psnr'] < 110 and 0 < frame['center'] < 110
                    and 0 <= frame['ssim'] <= 1 and 0 <= frame['center_ssim'] <= 1
                    and frame['uv'] <= 255, 'card quality')
    require(rows[0]['key'] == 1 and rows[0]['rate'] == START
            and sum(r['size'] for r in rows) <= MAX_BYTES, 'invalid card')
    out = {}
    for name, lo, hi in SECTIONS:
        part = [r for r in rows[lo:hi] if selected(r['i'])]
        for key in FIELDS:
            out[f'{name}_{key}'] = round(mean(r[key] for r in part), 7)
        out[f'{name}_bytes'] = sum(r['size'] for r in rows[lo:hi])
        out[f'{name}_keys'] = sum(r['key'] for r in rows[lo:hi])
    return out


def actions(data, item):
    value = data['startup']
    first, second = data['sender'][:2]
    expected = signal(*data['samples'][:2], first, second)
    require(expected['reason'] != 'invalid' and value['decision'] == expected,
            'inconsistent queue signal')
    found = expected['reason'] == 'backlog'
    apply = found and item['arm'] == 'B'
    require(value['action'] == ('applied' if apply else 'observe'), 'wrong action')
    result = dict(signal=expected['reason'], backlog=int(found), hinted=int(apply))
    end = data['sender'][-1]
    result['native_updates'] = end['rate_updates']
    result['feedback_us'] = end.get('rate_feedback_us')
    keys = {'pictures', 'decision', 'action'}
    if not apply:
        require(set(value) == keys, 'unexpected hint')
        return result
    timing = {'hint', 'hint_frame', 'hint_us', 'release_frame', 'release_us',
              'release_target', 'release_updates'}
    require(set(value) == keys | timing | {'release'} and
            all(count(value[k]) for k in timing), 'missing hint')
    hint = provisional_bps(expected['receive_bps'])
    begin = value['hint_frame']
    finish = value['release_frame']
    elapsed = value['release_us'] - value['hint_us']
    require(hint == value['hint'] and second['rate_encoded'] <= begin <= second['rate_encoded']+1
            and begin < finish < COUNT and value['hint_us'] >= second['rate_first_us']
            and LIFETIME*1e6-20_000 <= elapsed <= LIFETIME*1e6+250_000, 'hint interval')
    updates = value['release_updates']
    require(updates <= end['rate_updates'], 'feedback counter')
    if end['rate_updates']:
        require(end['rate_feedback_us'] >= value['hint_us'], 'hint over feedback')
    if updates:
        require(value['release'] == 'native' and end['rate_feedback_us'] <= value['release_us'],
                'late restore')
    else:
        require(value['release'] == 'expired' and value['release_target'] == START
                and (not end['rate_updates'] or end['rate_feedback_us'] >= value['release_us']),
                'missed expiry')
    hits = [p['i'] for p in value['pictures'][begin:finish+1] if p['rate'] == hint]
    result.update(hint=hint, hint_frame=begin, hint_us=value['hint_us'],
                  release=value['release'], released_frame=finish, elapsed_us=elapsed,
                  equal_rate_frames=len(hits), first_equal=hits[0] if hits else None)
    return result


def summary(data, item):
    result = history.summary(data, anchor(item))
    result.update(pictures(data['startup']['pictures']))
    result.update(actions(data, item))
    return result


def markers(record):
    events = record['milestones']
    require(type(events) is list and len(events) <= 512, 'invalid milestones')
    phases = [('boot', -1), ('material', -1), ('offer', -1), ('answer', -1), ('ice', -1)]
    phases += [(stage, i) for i in range(21) for stage in ('route', 'media')]
    phases += [(stage, 20) for stage in ('clock', 'close', 'released', 'written')]
    last = -1
    for i, event in enumerate(events):
        ms = event['elapsed_ms']
        require(i < len(phases) and (event['stage'], event['sample']) == phases[i]
                and type(event['sample']) is int and count(ms)
                and last <= ms <= (record['elapsed']+.01)*1000, 'progress sequence')
        last = ms
    if record['rc'] == 0:
        require(len(phases) == len(events), 'missing progress')
    return dict(last_stage=events[-1]['stage'] if events else 'none',
                last_sample=events[-1]['sample'] if events else -1, stage_ms=last)


def audit(root, dest):
    runs, records = repair.evidence(root, plan(), recipe=RECIPE,
                                    components=specification('startup')[1], reviewer=summary)
    frames, shifts = [], []
    for row in runs:
        slot = row['slot']
        if slot not in records:
            continue
        row.update(markers(records[slot]))
        if row['state'] in ('measured', 'partial'):
            frames.extend(dict(slot=slot, **f) for f in records[slot]['data']['startup']['pictures'])
    runs, pairs = repair.export_tables(runs, records, dest, probe_count=len(PROBES),
                                        extra=history.COUNTS+('backlog', 'hinted'))
    for i, group in enumerate(pairs):
        if group['state'] != 'paired':
            continue
        start = len(PROBES) + i*4
        block = runs[start:start+4]
        shift = dict(group=group['group'], mode=group['mode'], fault=group['fault'],
                     positive=sum(r['backlog'] for r in block), applied=sum(r['hinted'] for r in block))
        for name, _, _ in SECTIONS:
            for field in FIELDS + ('bytes', 'keys'):
                key = f'{name}_{field}'
                shift[key] = round(median(r[key] for r in block[1:3]) -
                                   median([block[0][key], block[3][key]]), 7)
        shifts.append(shift)
    if frames:
        write_csv(dest/'coding.csv', frames)
    if shifts:
        write_csv(dest/'differences.csv', shifts)
    return runs, pairs


if __name__ == '__main__':
    from argparse import ArgumentParser
    from pathlib import Path
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('dest', type=Path)
    args = parser.parse_args()
    runs, pairs = audit(args.root, args.dest)
    print('measured', sum(r['state']=='measured' for r in runs), len(runs))
    print('paired', sum(r['state']=='paired' for r in pairs), len(pairs))
