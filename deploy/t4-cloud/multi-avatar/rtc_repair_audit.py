"""Strict, offline reconstruction of local loopback repair experiments."""
import csv
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from rtc_lab_audit import summarize, mark, count, number, require
from rtc_repair_budget_audit import BASE, measure
from rtc_repair_lab import ARMS, FAULTS, TIMES
from rtc_repair_series import FILES, PROBES, kit, plan


def injection(data, item):
    r = data['repair']
    width, delay = FAULTS[item['fault']]
    direct = item['mode'] == 'direct'
    events = r['events']
    require((r['budget'], r['fault']) == (ARMS[item['arm']], item['fault']), 'wrong loss trial')
    require(isinstance(events, list) and len(events) == (len(TIMES) if width else 0), 'incomplete bursts')
    require(count(r['video']) and count(r['rtx']) and (r['video'] > 0) != direct, 'missing input')
    for e, target in zip(events, TIMES):
        require(e['due'] == target and count(e['removed']) and e['removed'] == width
                and number(e['first']) and number(e['last'])
                and target <= e['first'] <= target + 250 and e['first'] <= e['last'] < target + 1500,
                'wrong burst')
    require(r['video'] >= width * len(events), 'impossible input')
    result = dict(removed=width*len(events), video_seen=r['video'], rtx_seen=r['rtx'])
    q = r['feedback']
    if direct:
        require(q is None and r['rtx'] == 0, 'unexpected return path')
    else:
        require(all(count(q[k]) for k in ('seen','sent','overflow','peak','remaining'))
                and q['overflow'] == 0 and q['seen'] == q['sent'] + q['remaining']
                and 0 < q['sent'] <= data['turn']['inbound']
                and q['remaining'] <= 512 and q['peak'] <= 524288
                and number(q['floor_ms']) and number(q['peak_ms'])
                and delay <= q['floor_ms'] <= q['peak_ms']
                and ((delay and q['peak']) or (not delay and not q['peak_ms'] and not q['peak'])),
                'return delay')
        result.update(return_sent=q['sent'], pending_at_exit=q['remaining'],
                      feedback_floor_ms=q['floor_ms'], feedback_peak_ms=q['peak_ms'])
    return result


def summary(data, item):
    row = summarize(data, item)
    row.update(injection(data, item))
    wire = [dict(x, window=i) for i, x in enumerate(data['sender'], 1)]
    route = 'calibrated' if row['route'] == 'tcp' else 'ordinary'
    budget = measure(wire, ARMS[item['arm']], route)
    require(budget['budget_result'] == 'measured', 'budget ' + budget['budget_result'])
    row.update(budget)
    row.update({k: sum(t[k] for t in wire) for k in BASE})
    last = data['samples'][-1]['video']
    for key in ('nackCount', 'pliCount', 'retransmittedPacketsReceived', 'retransmittedBytesReceived'):
        value = last.get(key)
        require(value is None or count(value), 'invalid receiver count')
        row[key] = value
    return row
