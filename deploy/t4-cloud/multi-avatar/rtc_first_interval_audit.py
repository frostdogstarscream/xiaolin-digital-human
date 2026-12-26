"""Score the frozen first-interval rule on disjoint verified test series."""
import argparse
from collections import Counter
from pathlib import Path

import rtc_history_audit as validation
import rtc_repair_audit as calibration
from rtc_first_interval import signal
from rtc_lab_audit import require, write_csv

LINKS = ('direct', 'udp', 'tcp', 'rate_only', 'weak')
LIMITED = ('rate_only', 'weak')


def classify(runs, records, name):
    result = []
    for item in runs:
        slot = item['slot']
        row = dict(series=name, slot=slot, probe=int(item['group'] == '0'),
                   mode=item['mode'], arm=item['arm'], fault=item['fault'],
                   state=item['state'], reason='unmeasured')
        if item['state'] == 'measured':
            raw = records[slot]['data']
            row.update(signal(*raw['samples'][:2], *raw['sender'][:2]))
            row.update(initial_state=raw['samples'][0]['state'], next_state=raw['samples'][1]['state'])
        result.append(row)
    return result


def tally(rows):
    counts = []
    for name in ('calibration', 'validation'):
        for mode in LINKS:
            trials = [r for r in rows if r['series'] == name and r['mode'] == mode and not r['probe']]
            if not trials:
                continue
            valid = [r for r in trials if r['state'] == 'measured']
            found = Counter(r['reason'] for r in valid)
            hit = found['backlog']
            missed = len(valid) - hit
            counts.append(dict(series=name, mode=mode, scheduled=len(trials), measured=len(valid),
                               unmeasured=len(trials)-len(valid), backlog=hit, unconfirmed=found['unconfirmed'],
                               stable=found['stable'], route=found['route'],
                               other=missed-sum(found[k] for k in ('unconfirmed', 'stable', 'route')),
                               percent=round(100*hit/len(valid), 3) if valid else None))
    return counts


def eligible(rows):
    """A screening gate only. No access to the encoder or deployment."""
    valid = [r for r in rows if r['series'] == 'validation']
    if any(r['state'] == 'missing' or r['reason'] == 'invalid' or
           (r['probe'] and r['state'] != 'measured') for r in valid):
        return False
    if any(r['mode'] not in LIMITED and r['reason'] == 'backlog' for r in valid):
        return False
    checks = {r['mode']: r for r in tally(valid)}
    return (set(checks) == set(LINKS)-{'direct'} and
            all(r['measured'] > 0 for r in checks.values()) and
            all(2*checks[mode]['backlog'] >= checks[mode]['measured'] for mode in LIMITED))


def review(budget, history, dest):
    runs, records = calibration.evidence(budget, calibration.plan())
    train = classify(runs, records, 'calibration')
    runs, records = calibration.evidence(history, validation.plan(), recipe=validation.RECIPE,
                                         components=validation.specification('history')[1],
                                         reviewer=validation.summary)
    rows = train + classify(runs, records, 'validation')
    require(not any(r['state'] == 'missing' for r in rows), 'Incomplete series')
    dest.mkdir(parents=True, exist_ok=False)
    write_csv(dest/'positions.csv', rows)
    write_csv(dest/'totals.csv', tally(rows))
    return eligible(rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('budget', 'history', 'destination'):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    print('eligible for a separate loopback study', review(args.budget, args.history, args.destination))
