"""Describe observations coincident with browser freezes. Do not infer causality."""
import argparse
import csv
import gzip
import json
from pathlib import Path


FIELDS = ('window','time_ms','window_ms','freezeCount','freeze_ms','route_id','send_gap_ms',
          'receive_gap_ms','present_gap_ms','decode_peak_ms','rtt_ms','audio_lost','video_lost',
          'audio_buffer_ms','video_buffer_ms','playout_target_ms','framesDropped','nackCount')


def observed_loss(w):
    audio, video = w.get('audio_lost'), w.get('video_lost')
    if any(v is not None and v > 0 for v in (audio, video)):
        return 1
    return 0 if audio == 0 and video == 0 else None


def label(w):
    if not (w.get('freezeCount') or 0) > 0:
        return None
    loss = observed_loss(w)
    if loss is None:
        return 'loss_unknown'
    if loss:
        return 'with_loss'
    if w.get('receive_gap_ms') is None:
        return 'receive_unknown'
    if w['receive_gap_ms'] >= 140:
        return 'no_loss_receive_gap'
    return 'no_loss_other'


def freeze_rows(windows):
    def adjacent(w, j):
        if 0 <= j < len(windows):
            other = windows[j]
            # Do not join a long telemetry hole or the end-of-sender summary.
            if (other.get('run') == w.get('run') and abs(other['window']-w['window']) == 1
                    and not other.get('tx_final') and other.get('time_ms') is not None
                    and w.get('time_ms') is not None
                    and 0 < (other['time_ms']-w['time_ms'])*(other['window']-w['window']) <= 1800):
                return observed_loss(other)

    for i,w in enumerate(windows):
        kind = label(w)
        if kind:
            yield dict(category=kind, prior_loss=adjacent(w, i-1), next_loss=adjacent(w, i+1),
                       **{key:w.get(key) for key in FIELDS})


def export(root, destination):
    with (root/'avatar-engine-rtc-runs.csv').open(encoding='utf8',newline='') as f:
        runs = list(csv.DictReader(f))
    counters = {r['run']: [] for r in runs}
    if len(counters)!=len(runs):
        raise ValueError('Duplicate run')
    with gzip.open(root/'media.jsonl.gz','rt',encoding='utf8') as f:
        for line in f:
            w=json.loads(line)
            counters[w['run']].append(w)
    keys=('run','slot','arm','mode')
    with destination.open('x',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f, fieldnames=(*keys,'category','prior_loss','next_loss',*FIELDS),
                              lineterminator='\n')
        writer.writeheader()
        for r in runs:
            for row in freeze_rows(counters[r['run']]):
                writer.writerow({**{k:r.get(k) for k in keys},**row})


if __name__ == '__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('destination',type=Path)
    args=p.parse_args()
    export(args.root,args.destination)
