"""Offline test of the fixed, exploratory direct-UDP packet-burst hypothesis.

Reads privacy-filtered data only. Never import this module from transport code.
"""
import argparse
import csv
import gzip
import json
import math
from collections import Counter, defaultdict
from pathlib import Path


ANCHOR_MS = 1798124379935
PERIOD_MS = 300700
RADIUS_MS = 10000


def phase(time_ms):
    cycle = (time_ms - ANCHOR_MS + PERIOD_MS//2)//PERIOD_MS
    return cycle, time_ms - ANCHOR_MS - cycle*PERIOD_MS


def missing(row,key):
    value=row.get(key)
    return type(value) not in (int,float) or not math.isfinite(value) or value<0


def reject(run,w):
    if str(run.get('parallel'))!='0' or run.get('status') in ('parallel','guard_stop'):
        return 'parallel_or_guard'
    if run.get('mode') in ('reconnect','media_failure','fallback'):
        return 'deliberate_disconnect'
    if w.get('route_id')!=1:
        return 'other_or_unknown_route'
    if str(run.get('route_ok'))!='1' or run.get('protocol')!='udp' or run.get('relay'):
        return 'route_change_or_unverified'
    if type(w.get('time_ms')) is not int or missing(w,'window_ms') or not 500<=w['window_ms']<=1800:
        return 'invalid_duration_or_time'
    if missing(w,'audio_lost') or missing(w,'video_lost'):
        return 'missing_loss'
    return None


def tally(rows):
    sums=Counter()
    cycles=set()
    centers=set()
    bursts=set()
    for row in rows:
        cycles.add(row['cycle'])
        if 0<=row['offset_ms']<row['window_ms']:
            centers.add(row['cycle'])
        sums['ms']+=row['window_ms']
        sums['audio_lost']+=row['audio_lost']
        sums['video_lost']+=row['video_lost']
        if row['video_lost']>=100 or row['audio_lost']>=5:
            sums['bursts']+=1
            bursts.add(row['cycle'])
        for field in ('receive_gap_ms','freezeCount','freeze_ms'):
            if missing(row,field):
                sums['missing_'+field]+=1
            elif field=='receive_gap_ms':
                sums['gaps']+=int(row[field]>=140)
            else:
                sums[field]+=row[field]
    return dict(windows=len(rows),cycles=len(cycles),covered_centers=len(centers),
                observed_seconds=round(sums['ms']/1000,3),burst_cycles=len(bursts),
                burst_windows=sums['bursts'],gaps_140ms=sums['gaps'],
                missing_gap=sums['missing_receive_gap_ms'],missing_freeze=sums['missing_freezeCount'],
                missing_duration=sums['missing_freeze_ms'],
                **{k:sums[k] for k in ('video_lost','audio_lost','freezeCount','freeze_ms')},
                **{k+'_per_min':round(sums[k]*60000/sums['ms'],3) if sums['ms'] else None
                   for k in ('video_lost','audio_lost')})


def compare(runs,media,slots):
    if not slots or len(slots)!=len(set(slots)):
        raise ValueError('Distinct preselected slots required')
    index={row['run']:row for row in runs if row['slot'] in slots}
    if len(index)!=len(slots) or set(slots)!={r['slot'] for r in index.values()}:
        raise ValueError('Duplicate or missing slot')
    split=defaultdict(list)
    counts=Counter()
    excluded=Counter()
    keys=set()
    for w in media:
        if w['run'] not in index:
            continue
        identity=(w['run'],w['window'])
        if identity in keys:
            raise ValueError('Duplicate exposure')
        keys.add(identity)
        run=index[w['run']]
        counts[run['slot']]+=1
        why=reject(run,w)
        if why:
            excluded[why]+=1
            continue
        cycle,offset=phase(w['time_ms'])
        label='near' if abs(offset)<=RADIUS_MS else 'other'
        split[label].append(dict(w,cycle=cycle,offset_ms=offset,slot=run['slot']))
    groups={}
    by_cycle=[]
    for label in ('near','other'):
        rows=split[label]
        groups[label]=tally(rows)
        parts=defaultdict(list)
        for row in rows:
            parts[row['cycle']].append(row)
        for n,chunk in sorted(parts.items()):
            by_cycle.append(dict(group=label,cycle=n,center_ms=ANCHOR_MS+n*PERIOD_MS,
                                 slots=' '.join(sorted({r['slot'] for r in chunk})),**tally(chunk)))
    return dict(anchor_ms=ANCHOR_MS,period_ms=PERIOD_MS,radius_ms=RADIUS_MS,
                slots=slots,total_windows=len(keys),excluded=dict(excluded),
                missing_slots=[s for s in slots if not counts[s]],**groups),by_cycle


def export(source,dest,slots):
    with (source/'avatar-engine-rtc-runs.csv').open(encoding='utf8',newline='') as f:
        runs=list(csv.DictReader(f))
    with gzip.open(source/'media.jsonl.gz') as f:
        summary,cycles=compare(runs,(json.loads(line) for line in f),slots)
    dest.mkdir(parents=True,exist_ok=False)
    (dest/'summary.json').write_text(json.dumps(summary,indent=2,allow_nan=False)+'\n',encoding='utf8')
    if cycles:
        with (dest/'cycles.csv').open('x',encoding='utf8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(cycles[0]),lineterminator='\n')
            writer.writeheader()
            writer.writerows(cycles)
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('destination',type=Path)
    parser.add_argument('slots',nargs='+')
    a=parser.parse_args()
    print(json.dumps(export(a.source,a.destination,a.slots),allow_nan=False))
