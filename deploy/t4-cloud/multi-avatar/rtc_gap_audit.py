"""Validate the isolated pair of receiver policies without needing a browser or GPU."""
import argparse
import csv
import json
from pathlib import Path
from statistics import median

from rtc_gap_pattern import PROFILES,HOLD,BURST,LIMIT
from rtc_lab_audit import count,number,require,load_batches,mark,export_tables,summarize,write_csv
from rtc_lab_playout import review,presentation,export,display_table


def schedule():
    names=tuple(PROFILES)
    return [dict(slot=f'U{i*4+n:02}',position=str(n),group=str(i+1),
                 mode=name,seconds='18',arm=arm,config=arm)
            for i,name in enumerate(names+tuple(reversed(names)))
            for n,arm in enumerate('ABBA',1)]


def direct_schedule():
    # Every profile appears once in each phase within both directions.
    seq=(('clean',0),('once',650),('cluster',0),('spaced',650),
         ('spaced',0),('cluster',650),('once',0),('clean',650))
    return [dict(slot=f'H{i*4+n:02}',position=str(n),group=str(i+1),mode=name,seconds='18',
                 arm=arm,config=arm,offset_ms=str(offset),cutoff=str(4+int(offset!=0)))
            for i,(name,offset) in enumerate(seq+seq[::-1]) for n,arm in enumerate('ABBA',1)]


def settle_schedule():
    return [dict(p,slot='N'+p['slot'][1:],seconds='48',offset_ms='0',cutoff='4')for p in schedule()]


def check_queue(r,profile,offset=None):
    queue=r['holds']
    if offset is not None:
        stream=r['egress']
        require(count(offset) and offset in (0,650) and count(stream['offset']) and offset==stream['offset'] and 'turn' not in r and
                stream['detached'] is True and count(stream['sent']) and count(stream['submitted']) and
                stream['sent']==stream['submitted']==queue['seen'],'egress')
    else:
        require('egress' not in r and count(r['turn']['outbound']) and r['turn']['outbound']==queue['seen'],'relay')
    require(all(count(queue[k])for k in ('seen','delivered','pending')) and queue['pending']==0 and
            queue['seen']==queue['delivered']>0,'queue')
    events=queue['events']
    require(len(events)==len(PROFILES[profile]),'holds')
    done=0
    for start,e in zip(PROFILES[profile],events):
        start+=offset or 0
        require(all(number(e[k])for k in ('first','flushed','done')) and
                count(e['at']) and e['at']==start and done<=start<=e['first']<=start+60 and
                start+HOLD<=e['flushed']<=start+HOLD+50 and
                e['flushed']<=e['done']<=start+HOLD+200,'timing')
        require(all(count(e[k]) and e[k]>0 for k in ('held','drained','peak','batches','max_batch')) and
                1<=e['batches']<=e['drained']==e['held'] and e['peak']<=LIMIT and
                e['max_batch']<=BURST,'drain')
        done=e['done']
    require(sum(e['drained'] for e in events)<=queue['seen'],'count')
    return events


def delay(previous,current,field):
    n=current['jitterBufferEmittedCount']-previous['jitterBufferEmittedCount']
    require(count(n) and all(number(s[field]) for s in (previous,current)) and
            current[field]>=previous[field],'cumulative')
    if n:
        return round(1000*(current[field]-previous[field])/n,3)


def expect(row,before,high,quiet,arm,route=2):
    # In the lab both tracks are idle. Reconstruct from recorded inputs,
    # never from the hint read back by the browser.
    require(route in (1,2) and row['route_id']==route and 500<=row['window_ms']<=1800 and
            all(count(row[k]) for k in ('freezeCount','framesDecoded','audio_lost',
                'video_lost','present_gap_ms','receive_gap_ms')),'observation')
    if not row['framesDecoded']:
        return before,0,0,False,False
    weak=(row['freezeCount']>0 or row['audio_lost']>0 or row['video_lost']>0 or
          row.get('rtt_ms',0)>=180 or row['receive_gap_ms']>=140 and row['present_gap_ms']>=100)
    high=high+1 if weak else 0
    quiet=0 if weak else quiet+1
    ordinary=before
    if high>=2:
        ordinary=120
    elif quiet>=6:
        ordinary=60
    elif before==60 and (row['freezeCount'] or row['receive_gap_ms']>=200):
        ordinary=90
    a,v=row.get('audio_buffer_ms'),row.get('video_buffer_ms')
    eligible=(row['audio_lost']==row['video_lost']==0 and
              row['receive_gap_ms']>=220 and row['present_gap_ms']>=120 and
              number(a) and number(v) and a>=120 and v<90 and a-v>=60)
    applied=arm=='B' and eligible and ordinary!=120
    return (120 if applied else ordinary),high,quiet,eligible,applied


def windows(r,plan):
    rows=[]
    samples=r['samples']
    before,high,quiet=60,0,0
    for i,s in enumerate(samples):
        g=s['gap']
        require((g['schedule'],g['arm'])==(plan['mode'],plan['arm']) and
                g['before']==before and g['after'] in (60,90,120),'hint')
        row=g['row']
        if not i:
            require(row is None and g['after']==60,'initial')
            continue
        route=1 if 'offset_ms' in plan else 2
        wanted,high,quiet,eligible,applied=expect(row,before,high,quiet,plan['arm'],route)
        require(g['after']==wanted and row.get('playout_target_ms',wanted)==wanted,'decision')
        if row['framesDecoded']:
            require(row.get('playout_target_ms')==wanted,'missing_update')
        prior=samples[i-1]
        changes=dict(slot=plan['slot'],second=i,ms=s['at']-samples[0]['at'],
                     before=before,after=wanted,eligible=int(eligible),applied=int(applied))
        before=wanted
        for track in ('audio','video'):
            p,c=prior[track],s[track]
            require(row[track+'_lost']==max(0,c['packetsLost']-p['packetsLost']),'loss')
            mean=delay(p,c,'jitterBufferDelay')
            observed=row.get(track+'_buffer_ms')
            require((mean is None and observed is None) or
                    (number(mean) and count(observed) and abs(mean-observed)<=.501),'queue_average')
            changes[track+'_mean']=mean
            changes[track+'_target']=delay(p,c,'jitterBufferTargetDelay')
            changes[track+'_minimum']=delay(p,c,'jitterBufferMinimumDelay')
        for k in ('framesDecoded','freezeCount','framesDropped'):
            require(row[k]==s['video'][k]-prior['video'][k],'frames')
        for k in ('window_ms','freezeCount','freeze_ms','framesDecoded','framesDropped',
                  'video_lost','audio_lost','receive_gap_ms','present_gap_ms','decode_peak_ms','rtt_ms'):
            changes[k]=row.get(k)
        rows.append(changes)
    return rows


def evaluate(r,plan):
    offset=int(plan['offset_ms']) if 'offset_ms' in plan else None
    cutoff=4 if not offset else 5
    if offset is not None:
        require(plan['cutoff']==str(cutoff),'cutoff')
    result=summarize(r,dict(plan,mode='direct' if offset is not None else 'udp',config='smooth'))
    events=check_queue(r,plan['mode'],offset)
    timeline=windows(r,plan)
    audio,intervals=review(plan['slot'],r)
    player=presentation(plan['slot'],r)
    require(round(audio['later']/48,2)==result['concealed_later_ms'] and
            player['inbound_drops']==result['dropped'],'playback')
    first=r['samples'][cutoff]
    last=r['samples'][-1]
    result.update(holds=len(events),eligible=sum(t['eligible']for t in timeline),
        applied=sum(t['applied']for t in timeline),high=sum(t['after']==120 for t in timeline),
        return60=int(timeline[-1]['after']==60),player=player['player_drops'],
        later_freezes=last['video']['freezeCount']-first['video']['freezeCount'],
        later_frozen_ms=round(1000*(last['video']['totalFreezesDuration']-first['video']['totalFreezesDuration'])),
        later_concealed_ms=round((last['audio']['concealedSamples']-first['audio']['concealedSamples'])/48,2),
        later_gap=max(t['present_gap_ms'] for t in timeline[cutoff:]))
    for track in ('audio','video'):
        for metric in ('mean','target'):
            field=track+'_'+metric
            values=[t[field] for t in timeline[cutoff:] if t[field] is not None]
            require(values,'no_measurement')
            result['later_'+field]=round(median(values),3)
    return result


INPUTS={'rtc_gap_shape.py','rtc_gap_pattern.py','rtc_gap_client.cjs','rtc_transport.js','performance_monitor.js',
        'rtc_lab_audit.py','rtc_lab_playout.py','rtc_gap_audit.py'}


def audit(lock,folders,dest,*,direct=False,settle=False):
    require(not settle or direct,'settle scope')
    plans=settle_schedule() if settle else direct_schedule() if direct else schedule()
    with lock.open(encoding='utf8',newline='') as f:
        require(list(csv.DictReader(f))==plans,'lock')
    files=None
    for folder in folders:
        hashes=json.loads((folder/'plan.json').read_bytes())['files']
        if direct:
            require('rtc_direct_hold.py' in hashes,'direct_hook')
        if settle:
            require('rtc_settle_audit.py' in hashes,'settle_monitor')
        require(INPUTS<=set(hashes) and (files is None or hashes==files),'inputs')
        files=hashes
    data,ids=load_batches(folders,plans)
    runs,hints,shapes=[],[],[]
    for p in plans:
        slot=p['slot']
        row=mark(p,data.get(slot),ids.get(slot),reviewer=evaluate)
        runs.append(row)
        if row['state'] in ('measured','partial'):
            r=data[slot]['data']
            hints.extend(windows(r,p))
            shapes.extend(dict(slot=slot,**t) for t in check_queue(
                r,p['mode'],int(p['offset_ms']) if direct else None))
    runs,pairs=export_tables(runs,data,dest)
    display_table(runs,data,dest)
    export(runs,data,dest)
    for label,table in [('hints',hints),('holds',shapes)]:
        if table:
            write_csv(dest/(label+'.csv'),table)
    if settle:
        from rtc_settle_audit import postcheck
        postcheck(dest)
    return runs,pairs


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('lock',type=Path)
    parser.add_argument('dest',type=Path)
    parser.add_argument('batches',type=Path,nargs='+')
    parser.add_argument('--direct',action='store_true')
    parser.add_argument('--settle',action='store_true')
    args=parser.parse_args()
    rows,groups=audit(args.lock,args.batches,args.dest,direct=args.direct,settle=args.settle)
    print(sum(x['state']=='measured'for x in rows),'measured',
          sum(t['state']=='paired' for t in groups),'paired')
