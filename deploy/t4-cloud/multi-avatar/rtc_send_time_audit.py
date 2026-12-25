"""Offline check of negotiated send-time trials, including incomplete attempts."""
import argparse
import csv
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import zipfile

from rtc_encoder_rates import summarize as encoder
from rtc_start_quality import audit as initial, LOW_KBPS, valid
from rtc_trial_dataset import write_tables
from rtc_voice_experiment import audit

MODES = {'A': 'observe', 'B': 'pace'}
COUNTS = ('waited', 'measured', 'changed', 'other_task', 'missing', 'unstable',
          'total_us', 'wait_us')
FIELDS = tuple('stamp_'+x for x in COUNTS+('peak_us', 'active', 'supported'))+('pacing_waits',)


def stamps(rows, mode):
    """A valid interval must account for every wait, including unchanged packets."""
    if mode not in MODES.values():
        raise ValueError('Unknown send-time policy')
    count = Counter()
    peak = 0
    active = int(mode == 'pace')
    if not rows:
        return dict(stamp_result='no_windows')
    for i, r in enumerate(rows, 1):
        if (type(r.get('window')) is not int or r['window'] != i or
                any(type(r.get(k)) is not int or r[k] < 0 for k in FIELDS)):
            return dict(stamp_result='missing_counters', stamp_bad_window=i)
        if r['stamp_supported'] != 1 or r['stamp_active'] != active:
            return dict(stamp_result='negotiation', stamp_bad_window=i)
        values = {k: r['stamp_'+k] for k in COUNTS}
        n, high = values['measured'], r['stamp_peak_us']
        if (r['pacing_waits'] != values['waited'] or
                values['waited'] != n + values['other_task'] + values['missing'] + values['unstable'] or
                values['changed'] != n*active):
            return dict(stamp_result='counts', stamp_bad_window=i)
        # The correction path bounds individual elapsed and measured ages at 50 ms.
        if (not (int(n > 0) <= high <= min(1, n)*50_000) or
                not max(n, high) <= values['total_us'] <= n*high or
                not n <= values['wait_us'] <= n*50_000 or
                abs(values['total_us']-values['wait_us']) > 5001*n):
            return dict(stamp_result='duration', stamp_bad_window=i)
        peak = max(peak, high)
        count.update(values)
    status = 'measured' if count['measured'] else 'no_measurement'
    return dict(stamp_result=status, stamp_mode=mode, stamp_windows=len(rows),
                stamp_peak_us=peak, **{'stamp_'+k: count[k] for k in COUNTS})


def running_rate(rows):
    """After two startup windows. Missing intervals break a sequence, never count as zero."""
    longest = current = span = total = under = observed = streaks = 0
    first = None
    for i, r in enumerate(rows, 1):
        if type(r.get('window')) is not int or r['window'] != i:
            return dict(runtime_result='order')
        if i <= 2:
            continue
        ms = r.get('window_ms')
        kbps = r.get('video_kbps')
        if not valid(ms) or not 500 <= ms <= 1800 or not valid(kbps):
            current = 0
            continue
        observed += 1
        span += ms
        total += kbps*ms
        if kbps < LOW_KBPS:
            current += 1
            under += 1
            if current == 3:
                streaks += 1
                if first is None:
                    first = i-2
            longest = max(longest, current)
        else:
            current = 0
    complete = observed == len(rows)-2
    return dict(runtime_result=('missing' if not observed else 'full' if complete else 'partial'),
                runtime_windows=observed, runtime_unknown=max(0, len(rows)-2)-observed,
                runtime_ms=span, runtime_kbps=round(total/span, 2) if span else None,
                runtime_low_windows=under if observed else None,
                runtime_low_runs=streaks if observed >= 3 else None,
                runtime_first_low=first, runtime_longest=longest if observed else None)


def verify_package(source, plans):
    """Validate the locked archive and its manifest. Never extract or serve its assets."""
    with zipfile.ZipFile(source/'B.zip') as z:
        manifest = z.read('SHA256SUMS')
        build = hashlib.sha256(manifest).hexdigest()[:12]
        entries = [line.split('  ', 1) for line in manifest.decode().splitlines()]
        names = {k for _, k in entries}
        if (len(names) != len(entries) or len(z.namelist()) != len(entries)+1 or
                set(z.namelist()) != names | {'SHA256SUMS'} or
                any(hashlib.sha256(z.read(k)).hexdigest() != h for h, k in entries)):
            raise ValueError('Package content mismatch')
        path = 'avatar-2d/experiments/qwen-realtime-v2/rtc_transport.py'
        transport = hashlib.sha256(z.read(path)).hexdigest()
    if any(p.get('build') != build or p.get('transport_sha256') != transport for p in plans):
        raise ValueError('Unregistered transport source')
    return build


def audit_stamps(source, plans):
    verify_package(source, plans)
    attempts = [json.loads(line) for line in (source/'ab.jsonl').read_bytes().splitlines()]
    tables = audit(source, plans, 'WLAN')
    raw = defaultdict(list)
    for row in tables['media']:
        raw[row['run']].append(row)
    base = initial(tables['runs'], tables['media'])
    for slot, attempt, run, startup in zip(plans, attempts, tables['runs'], base, strict=True):
        mode = MODES.get(slot['arm'])
        if (not mode or slot.get('stamp_mode') != mode or slot['config'] != 'b4rates' or
                slot.get('rate_meter') != '1' or slot.get('slice_tcp') != '1' or
                (slot['mode'], slot['required_route'], slot['questions']) not in (
                    ('ordinary', 'direct_udp', '6'), ('calibrated', 'turn_tcp', '3')) or
                attempt.get('stamp_mode') != mode):
            raise ValueError('Unknown or out-of-order trial '+slot['slot'])
        rows = raw[run['run']]
        evidence = stamps(rows, mode)
        observed = (attempt.get('result') or {}).get('transport') or {}
        stats = attempt.get('stats') or {}
        if (observed.get('send_time') != mode or observed.get('rate_meter') is not True
                or stats.get('send_time') != mode):
            evidence['stamp_result'] = 'runtime_switch'
        trial = dict(**encoder(rows, True), **evidence, **running_rate(rows))
        run.update(trial)
        if run['status'] == 'ok' and (trial['stamp_result'] != 'measured' or
                                      trial['meter_result'] != 'observed'):
            run['status'] = 'stamp_review'
        startup.update(status=run['status'], **trial)
    tables['stamp'] = base
    return tables


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('plan', type=Path)
    parser.add_argument('dest', type=Path)
    args = parser.parse_args()
    with args.plan.open(encoding='utf-8-sig', newline='') as f:
        slots = list(csv.DictReader(f))
    result = audit_stamps(args.source, slots)
    write_tables(result, args.dest)
    print(dict(Counter(row['stamp_result'] for row in result['runs'])))
