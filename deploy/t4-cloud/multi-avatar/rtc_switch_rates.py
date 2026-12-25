"""Check sustained receive rates before and after a verified change of transport."""
import argparse
import csv
import gzip
from itertools import groupby
import json
from pathlib import Path
import re

from rtc_handoff_timing import read
from rtc_rate_exposure import blocks, summarize


def divide(run, events, windows):
    if len(windows) != int(run['windows']):
        raise ValueError('missing windows')
    for i, w in enumerate(windows, 1):
        if type(w.get('window')) is not int or w['window'] != i:
            raise ValueError('sequence gap')
    if (run['status'] != 'ok' or run.get('recovery_issues') != ''
            or run['route_ok'] != '1' or run.get('released') != 'True'):
        return 'incomplete', []
    peers = [e for e in events if e.get('probe') == 'False' and e.get('selected')]
    if not peers or peers[0]['selected'] != 'tcp':
        return 'unverified_tcp', []
    if len(peers) == 1:
        return 'no_switch', []
    if len(peers) != 2 or not peers[0].get('closedMs') or peers[-1].get('closedMs'):
        return 'sequence', []
    target = peers[-1]['selected']
    # A failed promotion may create a *new* TCP peer. Both legs would have
    # the same marker. Never infer their boundary from a change in bitrate.
    if target == 'tcp':
        return 'same_route_retry', []
    expected = {'prflx': ('prflx', '', 1), 'udp': ('relay', 'udp', 2)}.get(target)
    if not expected or (run['ice'], run['relay']) != expected[:2]:
        return 'route_mismatch', []
    if any(type(w.get('route_id')) is not int for w in windows):
        return 'unmarked', []
    legs = [(key, list(items)) for key, items in groupby(windows, lambda w: w['route_id'])]
    if [key for key, items in legs] != [3, expected[2]]:
        return 'boundary_missing', []
    return 'split', legs


def analyze(runs, events, media):
    ids = {r['run'] for r in runs}
    slots = {r['slot'] for r in runs}
    if (not runs or len(ids) != len(runs) or len(slots) != len(runs) or '' in ids
            or any(not re.fullmatch('[A-Z][0-9]{2}', s) for s in slots)):
        raise ValueError('ambiguous run or slot')

    def bind(rows):
        groups = {k: [] for k in ids}
        for row in rows:
            if row['run'] not in groups:
                raise ValueError('unbound observations')
            groups[row['run']].append(row)
        return groups

    timing, windows = bind(events), bind(media)
    decisions, rates, details = [], [], []
    for run in runs:
        slot, key = run['slot'], run['run']
        evidence, legs = divide(run, timing[key], windows[key])
        decisions.append(dict(slot=slot, evidence=evidence, windows=len(windows[key])))
        for route, leg in legs:
            offset = leg[0]['window'] - 1
            # Only rebase a complete, contiguous leg after checking the full
            # sequence. Export the original indices, including a partial tail.
            items = list(blocks([dict(w, window=i) for i, w in enumerate(leg, 1)]))
            rates.append(dict(slot=slot, route=route, first=offset+1, **summarize(leg, items)))
            for item in items:
                details.append(dict(item, slot=slot, route=route,
                                    first=offset+item['first'], last=offset+item['last']))
    return decisions, rates, details


def export(root, dest):
    with gzip.open(root/'media.jsonl.gz', 'rt', encoding='utf8') as f:
        tables = analyze(read(root,'runs'), read(root,'events'), (json.loads(s) for s in f))
    dest.mkdir(exist_ok=False, parents=True)
    for name, rows in zip(('boundaries', 'legs', 'groups'), tables):
        if rows:
            with (dest/(name+'.csv')).open('x', encoding='utf8', newline='') as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator='\n')
                w.writeheader()
                w.writerows(rows)
    return tables


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('dest', type=Path)
    export(**vars(parser.parse_args()))
