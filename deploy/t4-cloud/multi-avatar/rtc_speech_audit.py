"""Read-only verification for the offline decoded-speech experiment."""

from statistics import median

import rtc_history_audit as history
import rtc_repair_audit as repair
from rtc_lab_audit import count, require, write_csv
from rtc_repair_series import specification
from rtc_speech_lab import PROBES, anchor, plan
from rtc_start_queue_audit import markers

RECIPE = '9fd105a4d8d5df65894f17674626ea5012cd75dc3e4044ffd6eabf5c68fe2a32'
ACTIVE = tuple(ms for ms in range(120, 2240, 40) if ms not in (320, 1640, 1920))
MID = (960, 1000, 1040, 1080)
MASKS = ((), ACTIVE[:4], ACTIVE[-4:], MID, ACTIVE, ())
COUNTERS = ('reads', 'spanUs', 'early', 'late', 'longestUs')


def decode(trace, masked):
    """Report each opportunity, including silence and inconclusive time spans."""
    require(type(trace) is dict and set(trace) == set(COUNTERS) | {'active', 'speech'}
            and all(count(trace[k]) for k in COUNTERS), 'unexpected speech payload')
    reads = trace['reads']
    jitter = trace['early'] + trace['late']
    require(1750 <= reads <= 2340 and 17_500_000 <= trace['spanUs'] <= 23_400_000
            and 0 <= jitter < reads and 0 < trace['longestUs'] <= trace['spanUs']
            and bool(trace['late']) == (trace['longestUs'] > 15000), 'speech clock')
    require(type(trace['active']) is list and all(count(x) for x in trace['active'])
            and tuple(trace['active']) == ACTIVE and type(trace['speech']) is list
            and len(trace['speech']) == 6, 'phrase opportunities')
    rows, windows = [], []
    limit = reads * 160
    end = 0
    for cycle, row in enumerate(trace['speech']):
        require(type(row) is list and len(row) == len(ACTIVE), 'fragment coverage')
        scores, prev = {}, None
        gap = longest = 0
        mask = MASKS[cycle] if masked else ()
        for ms, point in zip(ACTIVE, row):
            dist = score = None
            if point is not None:
                require(type(point) is list and len(point) == 2 and type(point[0]) is int
                        and count(point[1]) and 700 <= point[1] <= 1000 and
                        abs(point[0]) <= 19200, 'match evidence')
                dist, score = point
                target = cycle * 49172 + ms * 16
                at = target + dist
                require(end <= at and at + 640 <= limit, 'invalid audio position')
                if prev is not None:
                    step = target - prev[0]
                    require(3 * step <= 4 * (at - prev[1]) and at - prev[1] <= step + 6720,
                            'non-monotonic match')
                prev = (target, at)
                scores[ms] = score
                gap = 0
            else:
                gap += 1
                longest = max(gap, longest)
            windows.append(dict(cycle=cycle + 1, ms=ms, masked=int(ms in mask),
                                shift_16k=dist, permille=score))
        if prev is not None:
            end = prev[1] + 640
        head, middle, tail = (sum(ms in scores for ms in region)
                              for region in (ACTIVE[:4], MID, ACTIVE[-4:]))
        unexpected = sum(ms not in scores and ms not in mask for ms in ACTIVE)
        false = sum(ms in scores for ms in mask)
        rows.append(dict(cycle=cycle + 1, matched=len(scores), head=head, core=middle,
                         tail=tail, missing_run=longest, control_missing=len(mask),
                         false_match=false, unmatched=unexpected,
                         p50=median(scores.values()) if scores else None))
    stats = dict(tap_reads=reads, tap_span_ms=trace['spanUs'] / 1000,
                 tap_early=trace['early'], tap_late=trace['late'],
                 tap_interval_max_ms=trace['longestUs'] / 1000,
                 tap_drift_ms=round(trace['spanUs']/1000 - (reads-1)*10, 3),
                 fragments=sum(r['matched'] for r in rows),
                 intact_heads=sum(r['head'] == 4 for r in rows),
                 intact_tails=sum(r['tail'] == 4 for r in rows),
                 false_match=sum(r['false_match'] for r in rows),
                 unmatched=sum(r['unmatched'] for r in rows))
    return stats, rows, windows


def summary(data, item):
    base = history.summary(data, anchor(item))
    r = data['repair']
    enabled = item['arm'] == 'B'
    require(count(r['observed']) and r['observed'] == int(enabled)
            and r['phrase'] == item['phrase'] and ('decoded' in data) == enabled,
            'speech tap mismatch')
    if enabled:
        stats, _, _ = decode(data['decoded'], item['phrase'] == 'masked')
        base.update(stats)
    return base


def control_ok(row):
    """Stop before the main schedule on a failed or inconclusive control."""
    if row['state'] != 'measured':
        return False
    if row['arm'] == 'A' or row['mode'] != 'direct':
        return True
    heads = 4 if row['phrase'] == 'masked' else 6
    return (row['false_match'] == 0 and row['intact_heads'] == heads
            and row['intact_tails'] == heads and row['unmatched'] <= 12
            and abs(row['tap_drift_ms']) <= 80)


def audit(root, dest):
    runs, records = repair.evidence(root, plan(), recipe=RECIPE,
                                    components=specification('speech')[1], reviewer=summary)
    cycles, windows = [], []
    for row in runs:
        slot = row['slot']
        if slot not in records:
            continue
        row.update(markers(records[slot]))
        if row['state'] in ('measured', 'partial') and row['arm'] == 'B':
            _, per, parts = decode(records[slot]['data']['decoded'], row['phrase'] == 'masked')
            cycles.extend(dict(slot=slot, **x) for x in per)
            windows.extend(dict(slot=slot, **x) for x in parts)
        if row['group'] == '0':
            row['control_ok'] = int(control_ok(row))
    if len(records) > len(PROBES):
        require(all(control_ok(row) for row in runs[:len(PROBES)]), 'failed control')
    runs, pairs = repair.export_tables(runs, records, dest, probe_count=len(PROBES),
                                        extra=history.COUNTS)
    if cycles:
        write_csv(dest/'phrases.csv', cycles)
        write_csv(dest/'fragments.csv', windows)
    return runs, pairs


if __name__ == '__main__':
    from argparse import ArgumentParser
    from pathlib import Path
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('dest', type=Path)
    options = parser.parse_args()
    runs, pairs = audit(options.root, options.dest)
    print('measured', sum(r['state'] == 'measured' for r in runs), len(runs))
    print('paired', sum(r['state'] == 'paired' for r in pairs), len(pairs))
