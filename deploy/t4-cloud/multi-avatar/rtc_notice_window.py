"""Post-hoc display timing for B4.149 simulated standby notices only.

Uses the same measured sessions. Does not infer TCP or microphone continuity,
real disconnection, submitted PCM or edge coverage from frame arrival time.
"""
import argparse
import csv
from pathlib import Path

from rtc_standby_audit import integer, require, schedule
from rtc_standby_groups import content, evaluate, seals

FIELDS = ('slot', 'phase', 'block', 'arm', 'case', 'gate', 'result',
          'ready_to_notice_ms', 'first_callback_to_notice_ms', 'notice_ms',
          'callbacks', 'presented_delta', 'presented_fps',
          'peak_with_edges_ms', 'first_lag_ms', 'last_age_ms')


def notice(report):
    events = [e for e in report['events'] if not e.get('probe') and 'outageMs' in e]
    require(len(events) == 1, 'ambiguous notice')
    item = events[0]
    ends = [k for k in ('restoredMs', 'closedMs') if item.get(k) is not None]
    require(len(ends) == 1, 'ambiguous end')
    begin, last = item['outageMs'], item[ends[0]]
    ready, first = item['readyMs'], item['frameMs']
    require(all(integer(t) for t in (ready, first, begin, last))
            and ready <= first <= begin < last, 'notice timing')
    # Half-open. Never count a replacement peer's first frame at closure.
    selection = [(f[0], f[1]) for f in report['frames'] if begin <= f[1] < last]
    require(all(integer(n, 1) and integer(t) for n, t in selection)
            and all(n < nn and t <= tt for (n, t), (nn, tt) in zip(selection, selection[1:])),
            'frame order')
    ticks = [begin] + [t for _, t in selection] + [last]
    row = dict(result='closed' if ends[0] == 'closedMs' else 'restored',
               ready_to_notice_ms=begin-ready, first_callback_to_notice_ms=begin-first,
               notice_ms=last-begin, callbacks=len(selection),
               peak_with_edges_ms=max(b-a for a, b in zip(ticks, ticks[1:])))
    if selection:
        row.update(first_lag_ms=selection[0][1]-begin, last_age_ms=last-selection[-1][1])
    if len(selection) >= 2:
        n = selection[-1][0]-selection[0][0]
        row.update(presented_delta=n, presented_fps=round(1000*n/(last-begin), 3))
    return row


def review(source, plan):
    pins = seals(source)
    planned = schedule(plan, 'N')
    require({x.name for x in source.glob('RN*') if x.is_dir()} <= {p['slot'] for p in planned}, 'extra')
    for item in planned:
        row = evaluate(source, item, pins)
        result = {k: item[k] for k in FIELDS[:5]}
        result['gate'] = row['gate']
        if row['gate'] == 'measured':
            report = content(source/item['slot'], 'browser')['report']
            details = notice(report)
            require(details['notice_ms'] == row['close_ms' if details['result'] == 'closed'
                                               else 'restored_ms'], 'cross-check')
            result.update(details)
        yield result


def export(source, plan, file):
    data = list(review(source, plan))
    with file.open('x', encoding='utf8', newline='') as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator='\n')
        writer.writeheader()
        writer.writerows(data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('plan', type=Path)
    parser.add_argument('file', type=Path)
    args = parser.parse_args()
    export(args.source, args.plan, args.file)
