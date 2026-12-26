"""Review post-echo data evidence and concurrent old-TCP frame gaps in B4.149.

The comparison window is the immediately preceding span of equal duration.
The overlap does not attribute a freeze to a probe. Neither path identifiers
nor browser-supplied free text are copied to the resulting tables.
"""
import argparse
import csv
from pathlib import Path

from rtc_refresh_audit import sample
from rtc_standby_audit import integer, proof, require, schedule
from rtc_standby_gaps import intervals
from rtc_standby_groups import BASIC, content, evaluate, seals

SCOPE = BASIC + ('gate', 'route', 'outcome')
PROBE = SCOPE + ('cycle', 'vote', 'tier', 'elapsed_ms', 'reads', 'accepted',
                 'initial', 'final', 'first_ms', 'extra_ms')
WINDOW = SCOPE + ('cycle', 'votes', 'confirmed', 'duration_ms', 'before_gap_ms',
                  'during_gap_ms', 'before_edge_ms', 'during_edge_ms')


def votes(event, row, cycle, vote):
    require(type(event.get('tier')) is int and event['tier'] in (1, 2), 'probe')
    samples = sample(event, row['arm'] == 'B', row['case'] == 'held')
    result = dict(cycle=cycle, vote=vote, tier=event['tier'],
                  elapsed_ms=event['closedMs'] - event['ms'],
                  reads=len(samples), accepted=int(event['accepted']))
    if samples:
        first, last = samples[0], samples[-1]
        result.update(initial=first['outcome'], final=last['outcome'],
                      first_ms=first['age_ms'], extra_ms=last['since_first_ms'])
    else:
        result.update(initial='held', final='held')
    return result


def clip(gaps, start, end):
    """Old/single peer only. Keep switch-boundary overlap separately."""
    duration = edge = 0
    for a, b, part in gaps:
        require(part in ('old', 'new', 'single', 'switch', 'unresolved'), 'part')
        overlap = max(0, min(end, b) - max(start, a))
        if part in ('old', 'single'):
            duration += overlap
        else:
            edge += overlap
    require(0 <= duration + edge <= end - start, 'overlap')
    return duration, edge


def check(report, row, peers):
    origin, limit = peers[0]['frameMs'], peers[-1]['questionsMs']
    require(peers[0]['selected'] == 'tcp', 'old')
    frames = report['frames']
    records = intervals(frames, peers)
    t0 = next(f[1] for f in frames if origin - 100 <= f[1] <= limit)
    gaps = [(item['start_ms'] + t0, item['end_ms'] + t0, item['segment']) for item in records]
    end = peers[0].get('closedMs', limit)
    previous = max(origin, t0)
    cycles = []
    for event in report['events']:
        if not event['probe']:
            continue
        if not event['data']:
            cycles.append([event])
        else:
            require(cycles and cycles[-1][-1]['closedMs'] <= event['ms'], 'order')
            cycles[-1].append(event)
    require(len(cycles) == 2, 'cycles')
    details, windows = [], []
    for i, group in enumerate(cycles, 1):
        require(2 <= len(group) <= 3, 'votes')
        a, b = group[0]['ms'], group[-1]['closedMs']
        span = b - a
        require(integer(a) and integer(b) and span > 0 and previous <= a - span < b <= end
                and all(integer(e['ms']) and integer(e['closedMs'], e['ms'], end)
                        for e in group), 'bound')
        previous = b
        entries = [votes(event, row, i, j) for j, event in enumerate(group[1:], 1)]
        details.extend(entries)
        hit = [v['tier'] for v in entries if v['accepted']]
        require(len(hit) <= 1, 'hit')
        before, edge = clip(gaps, a - span, a)
        during, change = clip(gaps, a, b)
        windows.append(dict(cycle=i, votes=len(entries), confirmed=hit[0] if hit else 0,
                            duration_ms=span, before_gap_ms=before, during_gap_ms=during,
                            before_edge_ms=edge, during_edge_ms=change))
    require(len(details) == row['checks'] and sum(v['accepted'] for v in details) == row['accepted']
            and sum(v['reads'] == 0 for v in details) == row['held']
            and sum(v['initial'] not in ('complete', 'held') for v in details) == row['initial_missing']
            and sum(max(0, v['reads']-1) for v in details) == row['refreshed']
            and sum(v['reads'] > 1 and v['accepted'] for v in details) == row['recovered'], 'counts')
    return details, windows


def review(source, plan):
    pins = seals(source)
    for item in schedule(plan, 'G'):
        row = evaluate(source, item, pins)
        scope = {k: row[k] for k in SCOPE if k in row}
        if row['gate'] != 'measured':
            yield [scope], [scope]
            continue
        report = content(source/item['slot'], 'browser')['report']
        result, peers = proof(report['events'], item, row['route'])
        require(all(row.get(k) == v for k, v in result.items()), 'line')
        details, windows = check(report, row, peers)
        yield [dict(scope, **entry) for entry in details], [dict(scope, **pair) for pair in windows]


def export(source, plan, target):
    rows = list(review(source, plan))
    target.mkdir()
    for i, (name, fields) in enumerate((('probes.csv', PROBE), ('windows.csv', WINDOW))):
        with (target/name).open('x', encoding='utf8', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, lineterminator='\n')
            writer.writeheader()
            writer.writerows(item for pair in rows for item in pair[i])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('source', 'plan', 'target'):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    export(args.source, args.plan, args.target)
