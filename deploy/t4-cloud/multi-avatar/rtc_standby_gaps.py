"""B4.149 post-hoc interval inspection. No network access.

Do not equate a missing JS callback with an observed freeze. Never attribute a
last-peer RTP counter to a prior peer. Only the measurement script's fixed
presentation/receive/processing/expected-display timestamps are used.
"""
import argparse
import csv
from pathlib import Path

from rtc_standby_audit import integer, presentation, proof, require, schedule
from rtc_standby_groups import BASIC, content, evaluate, seals


SCOPE = BASIC + ('gate', 'final_route')
CATEGORIES = ('switch', 'unresolved', 'callbacks', 'unknown_rx', 'long_rx', 'short_rx')
COUNTERS = {
    'video': ('packetsReceived', 'packetsLost', 'framesDecoded', 'framesDropped', 'freezeCount', 'freezeMs'),
    'audio': ('packetsReceived', 'packetsLost', 'concealedSamples', 'silentConcealedSamples', 'totalSamplesReceived'),
}
FINAL = tuple('last_' + track + '_' + field for track, keys in COUNTERS.items() for field in keys)
SUMMARY = SCOPE + ('gaps', 'gap_ms') + tuple(name + suffix for name in CATEGORIES
                                              for suffix in ('_count', '_ms')) + FINAL
DETAIL = SCOPE + ('n', 'segment', 'from_route', 'to_route', 'start_ms', 'end_ms',
                  'gap_ms', 'category', 'presented_delta', 'receive_delta_ms',
                  'start_decode_ms', 'end_decode_ms', 'expected_display_delta_ms')


def final_counters(report):
    result = {}
    for track, keys in COUNTERS.items():
        for key in keys:
            value = report[track].get(key)
            # RTP cumulative loss is signed. Never replace unavailable with 0.
            require(value is None or integer(value, -2**31 if key == 'packetsLost' else 0), 'rtp')
            result['last_' + track + '_' + key] = value
    return result


def intervals(frames, peers):
    stats = presentation(frames, peers)
    routes = [p.get('selected') for p in peers]
    require(all(r in ('prflx', 'udp', 'tcp') for r in routes), 'selected')
    routes = ['direct' if r == 'prflx' else r for r in routes]
    start, end = peers[0]['frameMs'], peers[-1]['questionsMs']
    rows = [f for f in frames if start - 100 <= f[1] <= end]
    pairs = list(zip(rows, rows[1:]))
    split = None
    if len(peers) == 2:
        matches = [k for k, (a, b) in enumerate(pairs) if
                   a[1] <= peers[0]['closedMs'] + 100 and b[1] >= peers[1]['frameMs'] - 100]
        if len(matches) == 1:
            split = matches[0]
            require(pairs[split][1][1] - pairs[split][0][1] == stats['switch_gap_ms'], 'switch')
    result = []
    for k, (a, b) in enumerate(pairs):
        dt = b[1] - a[1]
        if dt < 170:
            continue
        if len(peers) == 1:
            part = 'single'
        elif split is None:
            part = 'unresolved'
        else:
            part = 'old' if k < split else 'new' if k > split else 'switch'
        source = routes[-1] if part == 'new' else routes[0]
        item = dict(n=len(result) + 1, segment=part, start_ms=a[1] - rows[0][1],
                    end_ms=b[1] - rows[0][1], gap_ms=dt)
        if part != 'unresolved':
            item.update(from_route=source, to_route=routes[-1] if part == 'switch' else source)
        if part in ('switch', 'unresolved'):
            # Neither the presented frame index nor the receive clock can be
            # differenced reliably across a reset or uncertain peer boundary.
            item.update(category=part)
        else:
            step = b[0] - a[0]
            rx = b[2] - a[2] if integer(a[2]) and integer(b[2]) else None
            item.update(presented_delta=step, receive_delta_ms=rx,
                        start_decode_ms=a[3] if integer(a[3]) else None,
                        end_decode_ms=b[3] if integer(b[3]) else None,
                        expected_display_delta_ms=b[4]-a[4] if integer(a[4]) and integer(b[4]) else None)
            if step != 1:
                item['category'] = 'callbacks'
            elif rx is None or rx < 0:
                item['category'] = 'unknown_rx'
            else:
                item['category'] = 'long_rx' if rx >= 170 else 'short_rx'
        result.append(item)
    require(len(result) == stats['stall_count'] and
            sum(r['gap_ms'] for r in result) == stats['stall_ms'] and
            sum(r['gap_ms'] for r in result if r['category'] != 'switch') == stats['steady_stall_ms'], 'sum')
    return result


def review(source, plan):
    pins = seals(source)
    for stage in ('N', 'G'):
        for item in schedule(plan, stage):
            row = evaluate(source, item, pins)
            scope = {k: item[k] for k in BASIC}
            scope['gate'] = row['gate']
            if row['gate'] != 'measured':
                yield scope, []
                continue
            data = content(source/item['slot'], 'browser')['report']
            route = row['route']
            require(route in ('direct', 'udp', 'tcp') and data['route'] == route, 'route')
            scope['final_route'] = route
            _, peers = proof(data['events'], item, route)
            details = intervals(data['frames'], peers)
            total = dict(scope, gaps=len(details), gap_ms=sum(r['gap_ms'] for r in details),
                         **final_counters(data))
            for name in CATEGORIES:
                group = [r for r in details if r['category'] == name]
                total[name+'_count'] = len(group)
                total[name+'_ms'] = sum(r['gap_ms'] for r in group)
            require(total['gaps'] == row['stall_count'] and total['gap_ms'] == row['stall_ms'], 'line')
            yield total, [dict(scope, **r) for r in details]


def export(source, plan, target):
    reviewed = list(review(source, plan))
    target.mkdir()
    for name, fields, rows in (
            ('sessions.csv', SUMMARY, (row for row, _ in reviewed)),
            ('intervals.csv', DETAIL, (item for _, items in reviewed for item in items))):
        with (target/name).open('x', encoding='utf8', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, lineterminator='\n')
            writer.writeheader()
            writer.writerows(rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('source', 'plan', 'target'):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    export(args.source, args.plan, args.target)
