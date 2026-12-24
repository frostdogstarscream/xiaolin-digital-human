"""Order flow-local RTP gap observations relative to receiver pauses.

Each increase in the cumulative number of sequence gaps forces a sample at
feed_data. A pause recorded by that very call cannot have stalled that call.
The positions refer to the point of observation, not to when a packet was lost.
"""
import argparse
import csv
from collections import Counter,defaultdict
from pathlib import Path

from rtc_pressure_summary import COLUMNS


def classify(points):
    paused=False
    pause=None
    resume=None
    events=[]
    pending=0
    time=missing=stops=0
    confirmed=0
    longest=0
    for i,r in enumerate(points):
        stamp=r['elapsed_ms']
        delta=r['missing']-missing
        start=not paused and r['paused']==1
        end=paused and r['paused']==0
        if (delta<0 or stamp<time or r['paused'] not in (0,1) or r['stops']!=stops+start
                or r['inbound']!=r['readout']+r['buffered']):
            raise ValueError('Discontinuous pressure trace')
        if delta:
            since=stamp-resume if resume is not None else None
            if paused:
                # No incoming reads are expected from asyncio here. Keep any such row explicit.
                position='while_paused'
            elif not stops:
                position='first_pause_same_call' if start else 'before_pause'
            elif since<=100:
                position='after_resume_100ms'
            else:
                position='after_resume_later'
            events.append(dict(point=i+1,observed_ms=stamp,missing_delta=delta,
                               prior_stops=stops,new_pause=int(start),after_resume_ms=since,
                               buffered=r['buffered'],position=position))
        if start:
            pause=stamp
            pending=1
        if end:
            confirmed+=stamp-pause
            longest=max(longest,stamp-pause)
            resume=stamp
            pending=0
        paused=bool(r['paused'])
        time,missing,stops=stamp,r['missing'],r['stops']
    totals=Counter()
    for event in events:
        totals[event['position']]+=event['missing_delta']
    return dict(missing=missing,events=len(events),stops=stops,pending=pending,
                first_observation=events[0]['position'] if events else 'no_gap',
                before_pause=totals['before_pause'],first_pause_same_call=totals['first_pause_same_call'],
                while_paused=totals['while_paused'],after_resume_100ms=totals['after_resume_100ms'],
                after_resume_later=totals['after_resume_later'],ended_ms=confirmed,longest_ms=longest),events


def export(root):
    def load(kind):
        with (root/('avatar-engine-rtc-'+kind+'.csv')).open(encoding='utf8',newline='') as f:
            return list(csv.DictReader(f))
    series=defaultdict(list)
    for row in load('pressure'):
        series[row['run']].append({k:int(row[k]) for k in COLUMNS})
    totals=[]
    events=[]
    for r in load('runs'):
        info={k:r[k] for k in ('slot','block','mode','arm','status')}
        info['reader_verified']=int(r.get('reader_verified') or 0)
        if not info['reader_verified']:
            totals.append(info)
            continue
        points=series.pop(r['run'])
        if not points:
            raise ValueError('Missing observations')
        summary,changes=classify(points)
        if (any(summary[k]!=int(r['reader_'+k]) for k in ('stops','pending','missing'))
                or abs(summary['ended_ms']-int(r['reader_stopped_ms']))>summary['stops']
                or abs(summary['longest_ms']-int(r['reader_longest_ms']))>1):
            raise ValueError('Receiver samples and statistics disagree at '+r['slot'])
        totals.append(dict(info,**summary))
        events.extend(dict(info,**event) for event in changes)
    if series:
        raise ValueError('Unmatched receiver observations')
    for filename,values in [('pressure-timing',totals),('pressure-gaps',events)]:
        with (root/(filename+'.csv')).open('x',encoding='utf8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for v in values for k in v)) or ['slot'],
                                  lineterminator='\n')
            writer.writeheader()
            writer.writerows(values)
    return totals,events


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    export(parser.parse_args().root)
