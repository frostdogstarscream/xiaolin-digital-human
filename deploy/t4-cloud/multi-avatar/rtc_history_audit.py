"""Split initial NACK history failures from late repeats, using the local loss trace."""
from math import ceil
from pathlib import Path

import rtc_repair_audit as repair
from rtc_history_lab import CONFIGS, PROBES, plan
from rtc_lab_audit import count, number, require, write_csv
from rtc_repair_lab import FAULTS
from rtc_repair_series import specification


RECIPE = 'bd2962f0ae2a96d30d8b0ce1309fe869c501077b6a5cbc55bd86ddab404f5d60'
COUNTS = ('never_requested', 'initial_hit', 'initial_missing', 'repeat_missing',
          'missing_after_hit', 'requested_twice', 'late_first', 'extended_first',
          'other_requests', 'matched_requests', 'matched_misses')


def distribution(values):
    return sorted(values)[ceil(len(values)*.95)-1] if values else None


def account(trace, item, base, events):
    width = FAULTS[item['fault']][0]
    packets = trace['packets']
    require(type(packets) is list and len(packets) == base['removed'] == len(events)*width,
            'loss count')
    require(count(trace['conflicts']) and not trace['conflicts'] and count(trace['other']),
            'ambiguous loss trace')
    result = dict.fromkeys(COUNTS, 0)
    result['other_requests'] = trace['other']
    delays, ages = [], []
    for index, p in enumerate(packets):
        event = events[index // width]
        require(all(count(p[k]) for k in ('burst', 'ordinal', 'requests', 'hits', 'misses', 'extended')),
                'invalid packet counters')
        require(p['burst'] == index//width+1 and p['ordinal'] == index%width+1 and number(p['at_ms'])
                and event['first'] - .01 <= p['at_ms'] <= event['last'] + .01
                and (not index or packets[index-1]['at_ms'] <= p['at_ms']), 'wrong packet')
        n, hits, missing = p['requests'], p['hits'], p['misses']
        require(n == hits+missing and p['extended'] <= n, 'request total')
        if not n:
            require(all(p[k] is None for k in ('first_ms','first_age','first_hit','last_ms')),
                    'time without feedback')
            result['never_requested'] += 1
            continue
        age, hit, delay = p['first_age'], p['first_hit'], p['first_ms']
        require(number(delay) and number(p['last_ms']) and delay <= p['last_ms'] and
                count(age) and age <= 65535 and count(hit) and hit in (0, 1) and
                (hits > 0) == bool(hit), 'invalid first request')
        require(not 512 <= age < 1024 or p['extended'] > 0, 'unreported extended request')
        delays.append(delay)
        ages.append(age)
        result['initial_hit'] += hit
        result['initial_missing'] += 1-hit
        result['requested_twice'] += int(n > 1)
        result['late_first'] += int(age >= 1024)
        result['extended_first'] += int(512 <= age < 1024)
        result['matched_requests'] += n
        result['matched_misses'] += missing
        result['repeat_missing'] += missing-(1-hit)
        result['missing_after_hit'] += missing*hit
    require(result['matched_requests'] + trace['other'] == base['nack_requests'] and
            0 <= base['history_misses'] - result['matched_misses'] <= trace['other'] and
            result['initial_hit'] <= base['budget_first'], 'sender totals')
    return dict(result, first_ms_p95=distribution(delays), first_age_p95=distribution(ages))


def summary(data, item):
    history, budget = CONFIGS[item['axis']][item['arm']]
    r = data['repair']
    require(item['history'] == str(history) and item['budget'] == budget and
            count(r['history']) and r['history'] == history, 'history not applied')
    # In a ring comparison, both arms observe. In a cap comparison, both
    # have identical history. Keep the registered arm for group analysis.
    base = repair.summary(data, dict(item, arm=budget))
    base.update(account(r['trace'], item, base, r['events']))
    return base


def audit(root, dest):
    runs, records = repair.evidence(root, plan(), recipe=RECIPE,
                                    components=specification('history')[1], reviewer=summary)
    runs, pairs = repair.export_tables(runs, records, dest, probe_count=len(PROBES), extra=COUNTS)
    losses = []
    for r in runs:
        if r['state'] not in ('measured', 'partial'):
            continue
        trace = records[r['slot']]['data']['repair']['trace']
        losses.extend(dict(slot=r['slot'], **packet) for packet in trace['packets'])
    if losses:
        write_csv(dest/'losses.csv', losses)
    return runs, pairs


if __name__ == '__main__':
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('input', type=Path)
    p.add_argument('output', type=Path)
    args = p.parse_args()
    items, groups = audit(args.input, args.output)
    print('measured', sum(r['state'] == 'measured' for r in items), len(items))
    print('paired', sum(r['state'] == 'paired' for r in groups), len(groups))
