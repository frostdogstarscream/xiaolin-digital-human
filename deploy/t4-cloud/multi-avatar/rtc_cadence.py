"""Measure callback coverage from browser metadata. Never infer physical display FPS."""
import argparse
import csv
import gzip
import json
from collections import Counter
from pathlib import Path


def count(value, *, optional=False):
    if optional and value is None:
        return None
    if type(value) is not int or value < 0:
        raise ValueError("Expected a non-negative rounded frame value")
    return value


def delta(now, previous):
    return now - previous if now is not None and previous is not None else None


def percentile(hist, fraction):
    n = sum(hist.values())
    seen = 0
    for value in sorted(hist):
        seen += hist[value]
        if seen >= n * fraction:
            return value


class Cadence:
    """Keep only histograms. Start a new segment after a frame counter reset."""
    def __init__(self):
        self.previous = None
        self.events = Counter()
        self.present, self.display = Counter(), Counter()

    def add(self, row):
        n, p = count(row['frame']), count(row['presentation_ms'])
        r = count(row.get('received_ms'), optional=True)
        t = count(row.get('display_ms'), optional=True)
        old, self.previous = self.previous, (n, p, r, t)
        e = self.events
        e['callbacks'] += 1
        if not old:
            return
        step = n - old[0]
        if step <= 0:
            e['resets'] += 1
            return
        gap = p - old[1]
        if gap < 0 or row.get('skipped', step-1) != step-1:
            raise ValueError("Inconsistent frame sequence")
        expected, receive = delta(t, old[3]), delta(r, old[2])
        e['intervals'] += 1
        e['submitted_steps'] += step
        e['span_ms'] += gap
        self.present[gap] += 1
        if expected is None:
            e['missing_expected'] += 1
        elif expected < 0:
            e['expected_reversed'] += 1
        else:
            self.display[expected] += 1
            e['expected_same'] += expected == 0
            e['expected_over120'] += expected > 120
        if step > 1:
            e['multi'] += 1
            e['skipped'] += step - 1
            if expected is None or expected < 0:
                e['multi_unknown'] += 1
            elif expected <= 50:
                e['multi_through50'] += 1
            elif expected <= 120:
                e['multi_51_120'] += 1
            else:
                e['multi_over120'] += 1
        # These are metadata gaps between callbacks. In particular, receiveTime
        # is for this frame, not the last IP packet observed during the gap.
        if gap > 120:
            e['present_over120'] += 1
            if receive is None or receive < 0:
                e['receive_unknown'] += 1
            elif receive >= 140:
                e['receive_ge140'] += 1
            else:
                e['receive_lt140'] += 1

    def summary(self):
        e = self.events
        def rate(n):
            return round(n * 1000 / e['span_ms'], 3) if e['span_ms'] else None
        fields = ('callbacks', 'intervals', 'resets', 'submitted_steps', 'skipped', 'span_ms',
                  'multi', 'multi_through50', 'multi_51_120', 'multi_over120', 'multi_unknown',
                  'present_over120', 'receive_ge140', 'receive_lt140', 'receive_unknown',
                  'expected_same', 'expected_over120', 'expected_reversed', 'missing_expected')
        return dict(**{k: e[k] for k in fields},
                    trace_submit=rate(e['submitted_steps']), trace_callbacks=rate(e['intervals']),
                    present_p95=percentile(self.present, .95), present_max=max(self.present, default=None),
                    expected_p95=percentile(self.display, .95), expected_max=max(self.display, default=None))


def summarize(runs, frames):
    counters = {r['run']: Cadence() for r in runs}
    if len(counters) != len(runs) or not runs:
        raise ValueError("Empty or repeated run identifiers")
    for frame in frames:
        if frame.get('run') not in counters:
            raise ValueError("Unbound frame trace")
        counters[frame['run']].add(frame)
    result = []
    keys = ('slot', 'mode', 'arm', 'status', 'overflow', 'route_ok', 'decode_fps',
            'submit_fps', 'callback_fps', 'dropped', 'freezes', 'freeze_ms', 'max_gap_ms')
    for row in runs:
        values = counters[row['run']].summary()
        if int(row['frames']) != values['callbacks']:
            raise ValueError("Trace length does not match the run")
        result.append(dict(**{k: row.get(k) for k in keys}, **values))
    return result


def export(root, dest):
    with (root / 'avatar-engine-rtc-runs.csv').open(encoding='utf-8-sig', newline='') as f:
        runs = list(csv.DictReader(f))
    with gzip.open(root / 'frames.jsonl.gz', 'rt', encoding='utf8') as f:
        rows = summarize(runs, map(json.loads, f))
    with dest.open('x', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    return rows


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trial', type=Path)
    parser.add_argument('new_csv', type=Path)
    args = parser.parse_args()
    print(len(export(args.trial, args.new_csv)), 'runs')
