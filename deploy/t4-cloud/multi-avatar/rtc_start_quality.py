"""Audit initial bitrate separately from FPS without changing trial eligibility."""
import argparse
import csv
import gzip
import json
import math
from pathlib import Path

COUNT = 4
LOW_KBPS = 1100
REQUIRED = ('sent_frames', 'framesReceived', 'framesDecoded', 'max_frame_bytes', 'video_kbps')
METRICS = ('video_lost', 'audio_lost', 'freezeCount', 'freeze_ms',
           'rtt_ms', 'audio_buffer_ms', 'video_buffer_ms')


def valid(value):
    return type(value) in (float, int) and 0 <= value <= 1e10 and math.isfinite(value)


def startup(rows):
    """Only windows 1..4 qualify. Neither a late recovery nor a long outage restarts the clock."""
    selected = rows[:COUNT]
    status = 'missing'
    if (len(selected) == COUNT and all(type(r.get('window')) is int and r['window'] == i
                                      for i, r in enumerate(selected, 1))):
        if not all(valid(r.get('window_ms')) and 500 <= r['window_ms'] <= 1800 for r in selected):
            status = 'duration'
        elif not all(valid(r.get(k)) for r in selected for k in REQUIRED):
            status = 'counters'
        elif any(not r['sent_frames'] or not r['max_frame_bytes'] for r in selected):
            status = 'no_sender'
        else:
            status = 'ok'
    info = dict(evidence=status, windows=len(selected), span_ms=None, mean_kbps=None,
                under_limit=None, low=None, initial_peak_bytes=None, peak_bytes=None,
                sent=None, received=None, decoded=None)
    for k in METRICS:
        info[k] = None
        info[k+'_windows'] = sum(valid(r.get(k)) for r in selected)
    if status != 'ok':
        return info
    elapsed = sum(r['window_ms'] for r in selected)
    total = sum(r['video_kbps'] * r['window_ms'] for r in selected)
    low = sum(r['video_kbps'] < LOW_KBPS for r in selected)
    info.update(span_ms=elapsed, mean_kbps=round(total/elapsed, 2), under_limit=low,
                low=int(low >= 3 and total < LOW_KBPS * elapsed),
                initial_peak_bytes=selected[0]['max_frame_bytes'],
                peak_bytes=max(r['max_frame_bytes'] for r in selected),
                sent=sum(r['sent_frames'] for r in selected),
                received=sum(r['framesReceived'] for r in selected),
                decoded=sum(r['framesDecoded'] for r in selected))
    for k in METRICS:
        counts = [r[k] for r in selected if valid(r.get(k))]
        if counts:
            op = max if k in ('rtt_ms','audio_buffer_ms','video_buffer_ms') else sum
            info[k] = op(counts)
    return info


def audit(runs, media):
    windows = {r['run']: [] for r in runs}
    if not runs or len(windows) != len(runs) or len({r['slot'] for r in runs}) != len(runs):
        raise ValueError('Expected distinct attempts')
    for row in media:
        if row['run'] not in windows:
            raise ValueError('Unmatched media window')
        seq = windows[row['run']]
        if len(seq) < COUNT:
            seq.append(row)
        elif type(row.get('window')) is not int or row['window'] <= COUNT:
            raise ValueError('Unexpected restart')
    return [{**{k: r[k] for k in ('slot','run','build','block','mode','config','status')},
             **startup(windows[r['run']])} for r in runs]


def export(root, destination):
    with (root/'avatar-engine-rtc-runs.csv').open(encoding='utf-8-sig', newline='') as f:
        runs = list(csv.DictReader(f))
    with gzip.open(root/'media.jsonl.gz') as stream:
        rows = audit(runs, map(json.loads, stream))
    with destination.open('x', encoding='utf8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    return rows


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    export(args.root, args.destination)
