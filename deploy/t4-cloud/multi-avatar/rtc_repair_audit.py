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
    sent = wire[-1]['tx_rtx_total']
    expected = row['budget_first'] + row['budget_repeat'] - row['budget_skipped']
    require(count(sent) and count(wire[-1]['tx_rtx_pending']), 'missing transmission count')
    require(all(count(x[k]) for x in wire for k in (
        'tx_rtx_attempts', 'tx_rtx_completed', 'tx_rtx_cancelled', 'tx_rtx_errors')), 'bad transmission')
    require(sent == sum(x['tx_rtx_completed'] for x in wire)
            and expected == sum(x['tx_rtx_attempts'] for x in wire)
            and expected == sent + wire[-1]['tx_rtx_pending'] + sum(
                x['tx_rtx_cancelled'] + x['tx_rtx_errors'] for x in wire), 'transmission mismatch')
    row.update(tx_repairs=sent, tx_unconfirmed=expected-sent)
    last = data['samples'][-1]['video']
    for key in ('nackCount', 'pliCount', 'retransmittedPacketsReceived', 'retransmittedBytesReceived'):
        value = last.get(key)
        require(value is None or count(value), 'invalid receiver count')
        row[key] = value
    return row


# Digest of the source and calibration file manifest. Independent of zip times.
RECIPE = '3f134aa90b01e6727dc89fe384370e456d578531b3677dfcf4a2e48288f221e7'


def evidence(root, schedule, recipe=RECIPE, *, components=FILES, reviewer=summary):
    expected = [r['slot'] + '.json' for r in schedule]
    files = sorted(root.iterdir())
    require([p.name for p in files] == expected[:len(files)], 'Missing or unexpected slot')
    prior = None
    runs, records = [], {}
    for item, path in zip(schedule, files):
        require(path.is_file() and not path.is_symlink(), 'Unexpected directory')
        raw = path.read_bytes()
        r = json.loads(raw)
        kit.screening(r)
        require(r['item'] == item and r['slot'] == item['slot'], 'Wrong label')
        pins = r['files']
        digest = sha256(json.dumps(pins, sort_keys=True).encode()).hexdigest()
        require(set(pins) == components and digest == recipe and kit.MEDIA.items() <= pins.items(),
                'Source or calibration mismatch')
        require(number(r['start']) and number(r['elapsed']) and r['elapsed'] > 0 and
                (prior is None or r['start'] >= prior - .002), 'Concurrent or reordered runs')
        prior = r['start'] + r['elapsed']
        records[item['slot']] = r
        runs.append(mark(item, r, (digest, sha256(raw).hexdigest()), reviewer=reviewer))
    runs.extend(dict(r, state='missing') for r in schedule[len(runs):])
    return runs, records


def contrasts(runs, *, probe_count=len(PROBES), extra=()):
    from rtc_lab_audit import group_summary
    main = runs[probe_count:]
    pairs = group_summary(main)
    for i, group in enumerate(pairs):
        block = main[4*i:4*i+4]
        fault, = {r['fault'] for r in block}
        group['fault'] = fault
        if 'axis' in block[0]:
            group['axis'], = {r['axis'] for r in block}
        if group['state'] != 'paired':
            continue
        for key in ('removed', 'nack_requests', 'history_misses', 'nack_coalesced',
                    'budget_first', 'budget_repeat', 'budget_tcp_repeat', 'budget_excess',
                    'budget_skipped', 'budget_excess_bytes', 'rtx_seen', 'tx_repairs',
                    'retransmittedPacketsReceived', 'nackCount', 'pliCount', 'before_shaper_gaps', *extra):
            if all(count(row.get(key)) for row in block):
                a = median([block[0][key], block[3][key]])
                b = median([block[1][key], block[2][key]])
                group.update({key+'_A': a, key+'_B': b, key+'_delta': b-a})
        group['exposed'] = sum(r['budget_skipped'] > 0 for r in block)
    return pairs


def windows(item, data):
    slot = item['slot']
    for idx, (s, t) in enumerate(zip(data['samples'], data['sender'], strict=True)):
        v, a = s['video'], s['audio']
        yield dict(slot=slot, second=idx, at_ms=s['at']-data['samples'][0]['at'],
                   pair=s['state'], rtt_ms=s['rttMs'], decoded=v['framesDecoded'],
                   dropped=v['framesDropped'], freeze_count=v['freezeCount'],
                   frozen_ms=round(v['totalFreezesDuration']*1000),
                   video_loss=v['packetsLost'], audio_loss=a['packetsLost'],
                   audio_concealed=a['concealedSamples'], audio_received=a['totalSamplesReceived'],
                   audio_tx=t['tx_audio_total'], video_tx=t['clock_video_units'],
                   video_delay_s=v['jitterBufferDelay'], video_emitted=v['jitterBufferEmittedCount'],
                   encoded=t['rate_bytes'], bps=t['rate_current'], tx_max_gap=t['send_gap_ms'],
                   **{k: v.get(k) for k in ('nackCount', 'pliCount', 'retransmittedPacketsReceived')},
                   **{k: t[k] for k in t if k in BASE or k.startswith(('rtx_', 'tx_rtx_'))})


def audit(root, dest):
    runs, records = evidence(root, plan())
    return export_tables(runs, records, dest)


def export_tables(runs, records, dest, *, probe_count=len(PROBES), extra=()):
    from rtc_display_audit import measure as display
    from rtc_lab_audit import write_csv
    from rtc_lab_playout import export, display_table
    if len(records) > probe_count:
        require(all(r['state'] == 'measured' for r in runs[:probe_count]), 'Unverified probes')
    pairs = contrasts(runs, probe_count=probe_count, extra=extra)
    seconds, gaps, bursts = [], [], []
    for item in runs:
        if item['state'] in ('measured', 'partial'):
            slot = item['slot']
            data = records[slot]['data']
            seconds.extend(windows(item, data))
            gaps.extend(dict(slot=slot, **e) for e in display(data['trace'])[1])
            bursts.extend(dict(slot=slot, **e) for e in data['repair']['events'])
    dest.mkdir(exist_ok=False)
    for name, table in (('runs', runs), ('pairs', pairs), ('seconds', seconds),
                        ('events', gaps), ('bursts', bursts)):
        if table:
            write_csv(dest/(name+'.csv'), table)
    display_table(runs, records, dest)
    export(runs, records, dest)
    return runs, pairs


if __name__ == '__main__':
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('input', type=Path)
    p.add_argument('output', type=Path)
    args = p.parse_args()
    table, pairs = audit(args.input, args.output)
    print('measured', sum(r['state'] == 'measured' for r in table), len(table))
    print('paired', sum(r['state'] == 'paired' for r in pairs), len(pairs))
