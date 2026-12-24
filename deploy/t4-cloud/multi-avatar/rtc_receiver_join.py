"""Relate browser frame gaps only to whole device-counter intervals on that receiver.

No socket attribution. The WLAN totals include unrelated traffic. A skipped
video callback or a long receive interval is not itself proof of packet loss.
"""
import argparse
import bisect
import csv
import gzip
import hashlib
import json
import statistics
from pathlib import Path

from rtc_fast_nic import FAST_LIMIT
from rtc_nic_probe import COUNTERS,numeric


def increments(record,interval):
    if (record.get('stopped') is not True or record.get('full') is not False
            or record.get('interval_ms')!=interval or interval not in (50,1000)
            or not 2<=len(record.get('samples',()))<FAST_LIMIT):
        raise ValueError('Unverified interface sampler')
    low,high,cost=(20,90,15) if interval==50 else (500,1800,150)
    last=None
    spans=[]
    for row in record['samples']:
        if (not isinstance(row,list) or len(row) not in (2,len(COUNTERS)+2)
                or not all(numeric(i) for i in row)):
            raise ValueError('Bad interface counts')
        start,end,*values=row
        if end<start or (last and start<=last[1]):
            raise ValueError('Receiver time discontinuity')
        if last and values and last[2] and end-start<=cost and last[1]-last[0]<=cost:
            dt=(start+end-last[0]-last[1])//2
            changes=[v-old for v,old in zip(values,last[2])]
            if low<=dt<=high and min(changes)>=0:
                spans.append(dict(left=last[0],right=end,dt_ms=dt,**dict(zip(COUNTERS,changes))))
        last=start,end,values
    return spans


def browser(timing):
    if (timing.get('overflow')!=0 or timing.get('background') is not False
            or not numeric(timing.get('origin')) or timing.get('decoder') not in (
                'unknown','windows_hardware','software') or
            (timing.get('efficient') is not None and type(timing['efficient']) is not bool)
            or (timing.get('meanDecodeUs') is not None and not numeric(timing['meanDecodeUs']))):
        raise ValueError('Unverified browser timing')
    before,after=timing['begin'],timing['end']
    origin=timing['origin']
    if (not all(len(r)==2 and all(numeric(v) for v in r) for r in (before,after))
            or not origin<=before[0]<after[0]<=origin+700000 or before[1]>=after[1]):
        raise ValueError('Invalid browser clock')
    offsets=[wall-mono for mono,wall in (before,after)]
    if abs(offsets[1]-offsets[0])>16 or max(map(abs,offsets))>100:
        raise ValueError('Browser clock discontinuity')
    delays=timing['delays']
    if not isinstance(delays,list) or len(delays)>500:
        raise ValueError('Missing scheduler trace')
    previous=0
    for item in delays:
        if (not isinstance(item,list) or len(item)!=2 or any(not numeric(v) for v in item)
                or item[0]<previous or item[1]-item[0]<99 or item[1]>after[0]-origin+3):
            raise ValueError('Invalid scheduler trace')
        previous=item[1]
    return dict(left=origin+max(offsets)+3,right=origin+min(offsets)-3,elapsed=after[0]-origin+3,
                drift_ms=offsets[1]-offsets[0],decoder=timing['decoder'],efficient=timing.get('efficient'),
                decode_us=timing.get('meanDecodeUs'),delays=delays)


def inspect_gaps(frames,record,timing,interval):
    spans=increments(record,interval)
    clock=browser(timing)
    starts=[r['left'] for r in spans]
    def whole(a,b):
        # Allow clock uncertainty at each edge. Never split or interpolate a sample.
        lo=bisect.bisect_left(starts,a+clock['left'])
        hi=bisect.bisect_left(starts,b+clock['right'])
        return [s for s in spans[lo:hi] if s['right']<=b+clock['right']]
    def rate(values):
        return round(sum(r['bytes_recv'] for r in values)*8/sum(r['dt_ms'] for r in values),2)
    events=[]
    previous=None
    for row in frames:
        old,previous=previous,row
        t=row['presentation_ms']
        if not numeric(t) or t>clock['elapsed'] or not numeric(row['frame']):
            raise ValueError('Frame outside browser lifetime')
        if row.get('decode_ms') is not None and not numeric(row['decode_ms']):
            raise ValueError('Invalid decoding time')
        if not old or row['frame']<=old['frame']:
            continue
        dt=t-old['presentation_ms']
        a,b=old.get('received_ms'),row.get('received_ms')
        dg=b-a if numeric(a) and numeric(b) and a<=b<=clock['elapsed'] else None
        if dt<0:
            raise ValueError('Frame clock moved backwards')
        if dt<=120 and (dg is None or dg<140):
            continue
        event=dict(frame=row['frame'],presentation_ms=t,present_gap_ms=dt,receive_gap_ms=dg,
                   skipped=row['frame']-old['frame']-1,decoder_ms=row.get('decode_ms'),
                   scheduler_overlap_ms=max((max(0,min(t,y)-max(old['presentation_ms'],x+50))
                                             for x,y in clock['delays']),default=0),
                   evidence='no_long_receive_interval')
        events.append(event)
        if dg is None or dg<140:
            continue
        event['evidence']='coarse' if interval==1000 else 'insufficient'
        if interval==1000:
            continue
        probe=whole(a,b)
        ref=whole(a-2000,a)
        coverage=sum(v['dt_ms'] for v in probe)
        event.update(samples=len(probe),coverage_ms=coverage,prior_samples=len(ref))
        if len(probe)<2 or coverage<dg*.4 or len(ref)<20 or sum(v['dt_ms'] for v in ref)<1200:
            continue
        event.update(rx_kbps=rate(probe),prior_kbps=rate(ref),
                     rx_packets=sum(s['packets_recv'] for s in probe),
                     rx_errors=sum(s['errin'] for s in probe),rx_drops=sum(s['dropin'] for s in probe))
        if sum(v['packets_recv']==0 for v in ref)*5>len(ref) or event['prior_kbps']<400:
            event['evidence']='unstable_reference'
        elif event['rx_packets']==0 and event['rx_kbps']==0:
            event['evidence']='no_arrivals'
        elif event['rx_kbps']<=event['prior_kbps']*.1:
            event['evidence']='low_arrivals'
        else:
            event['evidence']='traffic_observed'
    summary=dict(interval_ms=interval,valid=len(spans),samples=len(record['samples']),
                 measured_ms=sum(s['dt_ms'] for s in spans),page_ms=clock['elapsed']-3,
                 median_interval_ms=statistics.median(s['dt_ms'] for s in spans) if spans else None,
                 scheduler_delays=len(clock['delays']),gaps=len(events),
                 **{k:clock[k] for k in ('drift_ms','decoder','efficient','decode_us')})
    return summary,events,spans


def audit_receiver(source,slots):
    """Validate identity, sampling config, and actual recorded cadence for each trial."""
    from rtc_voice_experiment import audit
    tables=audit(source,slots,'WLAN')
    tables['receiver']=[]
    keys={'receiver_probe':'rtc_receiver_clock.cjs','nic_probe':'rtc_fast_nic.py',
          'nic_base':'rtc_nic_probe.py'}
    probes={k:hashlib.sha256((source/'sealed'/name).read_bytes()).hexdigest() for k,name in keys.items()}
    attempts=map(json.loads,(source/'ab.jsonl').read_bytes().splitlines())
    for w,p,r in zip(attempts,slots,tables['runs'],strict=True):
        period=50 if p['arm']=='B' else 1000
        if (p['arm'] not in ('A','B') or p['config']!='b4slice' or p['mode']!='ordinary'
                or p['period_ms']!=str(period) or w.get('period_ms')!=period
                or any(p.get(k)!=v or w.get(k)!=v for k,v in probes.items())):
            raise ValueError('Receiver config mismatch at '+p['slot'])
        path=source/(w['key']+'-nic.json')
        if not path.is_file():
            r['nic_verdict']='missing'
            continue
        record=json.loads(path.read_bytes())
        if record.get('run')!=r['run']:
            raise ValueError('Mixed receiver runs')
        frames=[f for f in tables['frames'] if f['run']==r['run']]
        if not frames or not record.get('browser') or not record.get('device'):
            r['nic_verdict']='missing'
            continue
        try:
            s,events,_=inspect_gaps(frames,record['device'],record['browser'],period)
        except (KeyError,TypeError,ValueError):
            r['nic_verdict']='unverified'
            continue
        r.update(nic_period=period,nic_median=s['median_interval_ms'],nic_valid=s['valid'],
                 nic_intervals=s['samples']-1,nic_run_ms=s['measured_ms'],nic_page_ms=s['page_ms'],
                 nic_verdict='measured',nic_events=len(events))
        tables['receiver'].extend(dict(run=r['run'],**e) for e in events)
    return tables


def export(source,trial_dir,slot,output):
    """Match one predeclared slot. Emit only counters relative to the receiver."""
    data=json.loads(Path(source).read_bytes())
    with (trial_dir/'avatar-engine-rtc-runs.csv').open(encoding='utf8') as f:
        matches=[r for r in csv.DictReader(f) if r['slot']==slot]
    if len(matches)!=1 or data.get('run')!=matches[0]['run']:
        raise ValueError('Unmatched receiver record')
    with (trial_dir/'sampler.csv').open(encoding='utf8') as f:
        plan=[r for r in csv.DictReader(f) if r['slot']==slot]
    if len(plan)!=1 or plan[0]['period_ms'] not in ('1000','50'):
        raise ValueError('Unverified sampling rate')
    with gzip.open(trial_dir/'frames.jsonl.gz','rt',encoding='utf8') as f:
        frames=[r for line in f if (r:=json.loads(line))['run']==data['run']]
    if not frames or len(frames)!=int(matches[0]['frames']):
        raise ValueError('Missing frame data')
    totals,events,spans=inspect_gaps(frames,data['device'],data['browser'],int(plan[0]['period_ms']))
    origin=data['browser']['origin']
    for row in spans:
        row.update(left=row['left']-origin,right=row['right']-origin)
    output.mkdir(parents=True,exist_ok=False)
    for name,rows in [('summary',[dict(slot=slot,**totals)]),('gaps',events),('net',spans)]:
        if not rows:
            continue
        with (output/(name+'.csv')).open('x',encoding='utf8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for row in rows for k in row)),
                                  lineterminator='\n')
            writer.writeheader()
            writer.writerows(rows)
    with (output/'timers.csv').open('x',encoding='utf8',newline='') as f:
        writer=csv.writer(f,lineterminator='\n')
        writer.writerow(['start_ms','end_ms'])
        writer.writerows(data['browser']['delays'])
    return totals,events


if __name__=='__main__':
    args=argparse.ArgumentParser()
    args.add_argument('source',type=Path)
    args.add_argument('trial_dir',type=Path)
    args.add_argument('slot')
    args.add_argument('output',type=Path)
    export(**vars(args.parse_args()))
