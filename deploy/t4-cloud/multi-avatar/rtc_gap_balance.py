"""Counterbalance the same direct-media experiment and keep same-policy controls separate."""
from collections import defaultdict
import csv
import json
from statistics import median

from rtc_gap_audit import INPUTS, evaluate, check_queue, windows
from rtc_lab_audit import load_batches, mark, require, write_csv, number
from rtc_lab_playout import display_table, export


DESIGN = (
    ('cluster', 'ABBA', 'BAAB'),
    ('spaced', 'BAAB', 'ABBA'),
    ('cluster', 'AAAA', 'BBBB'),
    ('spaced', 'BBBB', 'AAAA'),
    ('spaced', 'ABBA', 'BAAB'),
    ('cluster', 'BAAB', 'ABBA'),
)
IDENTITY = ('recipe', 'browser', 'python', 'aiortc', 'av', 'gpu')
TOTALS = ('early_freezes', 'early_frozen_ms', 'later_freezes', 'later_frozen_ms',
          'freezes', 'frozen_ms', 'early_samples', 'later_samples', 'later_silent',
          'full_samples', 'full_silent', 'dropped', 'player', 'loss_video', 'loss_audio', 'applied')
MEDIANS = ('first_ms', 'decode_hz', 'submit_hz', 'callback_hz', 'clock_abs_p95_ms',
           'later_gap', 'later_audio_mean', 'later_video_mean')


def schedule():
    order = []
    for block, (mode, left, right) in enumerate(DESIGN, 1):
        kind = 'exchange' if left[0] != left[1] else 'same'
        for i, pattern in enumerate((left, right)):
            for j, arm in enumerate(pattern, 1):
                order.append(dict(slot=f'Z{len(order)+1:02}', block=str(block), kind=kind,
                                  group=str(2*block-1+i), pattern=pattern, position=str(j),
                                  mode=mode, seconds='18', arm=arm, config=arm,
                                  offset_ms='0', cutoff='4'))
    return order


def split(samples, cutoff):
    """The baseline is part of the opening total, as in the original display counts."""
    early, final = samples[cutoff], samples[-1]
    a, b = early['audio'], final['audio']
    v = early['video']
    return dict(early_freezes=v['freezeCount'], early_frozen_ms=round(v['totalFreezesDuration']*1000),
                early_samples=a['concealedSamples'], full_samples=b['concealedSamples'],
                later_samples=b['concealedSamples']-a['concealedSamples'],
                full_silent=b['silentConcealedSamples'],
                later_silent=b['silentConcealedSamples']-a['silentConcealedSamples'])


def score(stream, item):
    result = evaluate(stream, item)
    require(all(set(sample['gap']) == {'arm', 'schedule', 'before', 'after', 'row'}
                for sample in stream['samples']), 'other observations')
    counts = split(stream['samples'], int(item['cutoff']))
    require(counts['early_freezes'] + result['later_freezes'] == result['freezes'] and
            abs(counts['early_frozen_ms'] + result['later_frozen_ms'] - result['frozen_ms']) <= 1 and
            counts['later_silent'] <= counts['later_samples'] and
            round(counts['later_samples']/48, 2) == result['later_concealed_ms'] and
            round(counts['full_samples']/48, 2) == result['concealed_ms'], 'endpoint check')
    result.update(counts)
    return result


def alignment(rows):
    if not all(row['state'] == 'measured' for row in rows):
        return 'incomplete'
    if any(len({row[key] for row in rows}) != 1 for key in IDENTITY):
        return 'different'
    return 'paired'


def summary(rows):
    require(rows and all(number(r.get(k)) for r in rows for k in TOTALS+MEDIANS), 'missing value')
    result = {key: sum(r[key] for r in rows) for key in TOTALS}
    result.update({key: round(median(r[key] for r in rows), 4) for key in MEDIANS})
    result['runs'] = len(rows)
    result['later_per_run_ms'] = result['later_frozen_ms']/len(rows)
    for key in ('early_samples', 'later_samples', 'later_silent', 'full_samples', 'full_silent'):
        result[key+'_ms'] = round(result[key]/48, 4)
    return result


def difference(rows, key):
    """Positive means more in B. Always average over an equal number of sessions."""
    a, b = ([row[key] for row in rows if row['arm'] == arm] for arm in 'AB')
    require(a and len(a) == len(b) and all(number(x) for x in a+b), 'unequal')
    return (sum(b)-sum(a))/len(a)


def comparisons(rows):
    expected = schedule()
    require(len(rows) == len(expected) and all(row.items() >= plan.items()
            for row, plan in zip(rows, expected, strict=True)), 'order')
    groups, blocks, positions, results = [], [], [], []
    pools = defaultdict(list)
    for start in range(0, len(rows), 8):
        block = rows[start:start+8]
        first = block[0]
        common = dict(block=first['block'], mode=first['mode'], kind=first['kind'])
        same = first['kind'] == 'same'
        state = alignment(block)
        record = dict(common, state=state, first=first['slot'], last=block[-1]['slot'])
        blocks.append(record)
        for four in (block[:4], block[4:]):
            group = dict(common, group=four[0]['group'], pattern=four[0]['pattern'],
                         first=four[0]['slot'], last=four[-1]['slot'], state=alignment(four))
            groups.append(group)
            if group['state'] != 'paired':
                continue
            edges = [four[0], four[3]]
            middle = four[1:3]
            for label, pair in (('outer', edges), ('inner', middle)):
                positions.append(dict(group, location=label, arm=pair[0]['arm'], **summary(pair)))
            for key in ('later_frozen_ms', 'later_samples', 'full_samples'):
                delta = (sum(r[key] for r in middle) - sum(r[key] for r in edges))/2
                group[key+'_inner_minus_outer'] = delta
                if not same:
                    group[key+'_B_minus_A'] = difference(four, key)
        if state != 'paired' or same:
            continue
        for key in ('later_frozen_ms', 'later_samples', 'full_samples'):
            record[key+'_B_minus_A'] = difference(block, key)
        for row in block:
            for name in ('block_'+row['block'], row['mode'], row['pattern'],
                         row['mode']+'_'+row['pattern'], 'all'):
                pools[name].append(row)
    for name, seq in pools.items():
        require(alignment(seq) == 'paired', 'mixed environment')
        for arm in 'AB':
            subset = [r for r in seq if r['arm'] == arm]
            require(len(subset)*2 == len(seq), 'unbalanced arms')
            results.append(dict(scope=name, arm=arm, **summary(subset)))
    return groups, blocks, positions, results


def audit(lock, folders, dest):
    order = schedule()
    with lock.open(encoding='utf8', newline='') as f:
        require(list(csv.DictReader(f)) == order, 'lock')
    required = INPUTS | {'rtc_direct_hold.py', 'rtc_gap_balance.py'}
    previous = None
    for folder in folders:
        inputs = json.loads((folder/'plan.json').read_bytes())['files']
        require(required <= inputs.keys() and (previous is None or inputs == previous), 'inputs')
        previous = inputs
    data, ids = load_batches(folders, order)
    runs, hints, holds = [], [], []
    for trial in order:
        slot = trial['slot']
        r = mark(trial, data.get(slot), ids.get(slot), reviewer=score)
        runs.append(r)
        if r['state'] in ('measured', 'partial'):
            raw = data[slot]['data']
            hints.extend(windows(raw, trial))
            holds.extend(dict(slot=slot, **h) for h in check_queue(raw, trial['mode'], 0))
    groups, blocks, positions, results = comparisons(runs)
    dest.mkdir(exist_ok=False)
    for table, records in [('runs', runs), ('pairs', groups), ('blocks', blocks),
                           ('positions', positions), ('contrasts', results),
                           ('hints', hints), ('holds', holds)]:
        if records:
            write_csv(dest/(table+'.csv'), records)
    display_table(runs, data, dest)
    export(runs, data, dest)
    return runs, groups
