"""Recheck the opt-in browser observer against archived decoded-frame callbacks.

The one-second slices use presentation time. They cannot reproduce the precise
timing of getStats or the lag of the websocket on the original connection.
"""
from collections import defaultdict
import csv
import gzip
import json
import math
from pathlib import Path
import subprocess
import sys

GATEWAY = Path(__file__).resolve().parents[3] / 'avatar-2d/experiments/qwen-realtime-v2'
SCRIPT = """
const observer = require('./performance_monitor.js').framePairs();
const groups = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const result = groups.map(windows => {
  observer.reset();
  return windows.map(window => {
    for(const [n,p,r,d] of window){
      observer.observe({presentedFrames:n,presentationTime:p,receiveTime:r,
                        processingDuration:d==null?undefined:d/1000});
    }
    return observer.read();
  });
});
process.stdout.write(JSON.stringify(result));
"""


def check_frames(rows):
    """Reject reordered or joined sources rather than silently reassigning a gap."""
    last = None
    for row in rows:
        if not isinstance(row, list) or len(row) != 4:
            raise ValueError("unexpected trace shape")
        n, p, r, d = row
        if (type(n) is not int or not 0 < n < 2**53 or type(p) is not int or not 0 <= p < 2**53 or
                any(x is not None and (type(x) not in (int, float) or not math.isfinite(x))
                    for x in (r, d)) or
                last and (last[0] >= n or last[1] >= p)):
            raise ValueError("trace counters invalid")
        last = row


def windows(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row[1] // 1000].append(row)
    return list(groups.values())


def us(ms):
    return math.floor(ms * 1000 + .5)


def expected(rows, prior):
    events = []
    for number, frame in enumerate(rows, 1):
        if prior is not None:
            step, gap = frame[0] - prior[0], frame[1] - prior[1]
            if gap > 60000 or step > 100000:
                raise ValueError("timeline discontinuity")
            if gap >= 120:
                receive = None
                if (step == 1 and frame[2] is not None and prior[2] is not None and
                        0 <= prior[2] <= prior[1] and prior[2] <= frame[2] <= frame[1] and
                        frame[2] - prior[2] <= 60000):
                    receive = us(frame[2] - prior[2])
                decode = us(frame[3]) if frame[3] is not None and 0 <= frame[3] <= 60000 else None
                events.append([number, step, us(gap), receive, decode])
        prior = frame
    return events


def verify(groups, results):
    # Import lazily so simply importing this CLI has no effect on sys.path.
    sys.path.insert(0, str(GATEWAY))
    try:
        from performance_monitor import PerformanceMonitor
    finally:
        sys.path.pop(0)
    totals = dict(callbacks=0, windows=0, gaps=0, paired=0, receive_120=0,
                  shorter_receive=0, skipped=0, unavailable=0, overflow=0,
                  differing_maxima=0, crossed_boundary=0)
    prior = None
    for records, result in zip(groups, results, strict=True):
        checked = PerformanceMonitor.frame_pairs({'frame_pairs': result})
        if checked != {'frame_pairs': result}:
            raise ValueError("rejected server payload")
        expected_events = expected(records, prior)
        if (result["events"] != expected_events[:8] or result["gaps"] != len(expected_events)
                or result["invalid"] or result["callbacks"] != len(records)
                or result["intervals"] != len(records) - int(prior is None)):
            raise ValueError("pair observer disagrees with archive")
        candidates = ([prior] if prior else []) + records
        receive_gaps = [us(b[2]-a[2]) for a,b in zip(candidates, candidates[1:])
                        if a[2] is not None and b[2] is not None and b[2]>=a[2]]
        for index, step, gap, receive, decode in result['events']:
            totals['crossed_boundary'] += int(index == 1)
            if step != 1:
                totals['skipped'] += 1
            elif receive is None:
                totals['unavailable'] += 1
            else:
                totals['paired'] += 1
                totals['receive_120' if receive >= 120000 else 'shorter_receive'] += 1
                # The maximum over every callback pair in that second can
                # differ from the arrival interval for the affected pair.
                totals['differing_maxima'] += int(max(receive_gaps) != receive)
        totals['overflow'] += result['overflow']
        totals['gaps'] += result['gaps']
        totals['callbacks'] += result['callbacks']
        totals['windows'] += 1
        prior = records[-1]
    return totals


def replay(groups):
    for frames in groups:
        check_frames(frames)
    slices = [windows(frames) for frames in groups]
    res = subprocess.run(["node", "-e", SCRIPT], cwd=GATEWAY,
                         input=json.dumps(slices, allow_nan=False).encode(), capture_output=True,
                         check=True, timeout=90)
    return [verify(group, output) for group, output in zip(slices, json.loads(res.stdout), strict=True)]


def archive(root):
    with (root / 'avatar-engine-rtc-runs.csv').open(encoding='utf-8-sig', newline='') as f:
        runs = list(csv.DictReader(f))
    groups = {run["run"]: [] for run in runs}
    if not runs or len(groups) != len(runs):
        raise ValueError("ambiguous run index")
    with gzip.open(root / 'frames.jsonl.gz', 'rt', encoding='utf8') as f:
        for line in f:
            row = json.loads(line)
            groups[row['run']].append([row[k] for k in
                                       ('frame','presentation_ms','received_ms','decode_ms')])
    if any(len(groups[r["run"]]) != int(r["frames"] or 0) for r in runs):
        raise ValueError("missing or excess callbacks")
    results = replay(list(groups.values()))
    return dict(attempts=len(runs), with_frames=sum(bool(x) for x in groups.values()),
                **{k: sum(item[k] for item in results) for k in results[0]})


if __name__ == "__main__":
    if not sys.argv[1:]:
        raise SystemExit("Supply one or more numeric archive folders")
    for folder in sys.argv[1:]:
        print(json.dumps(archive(Path(folder)), sort_keys=True))
