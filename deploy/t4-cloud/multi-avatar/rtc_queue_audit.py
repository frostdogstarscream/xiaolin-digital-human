"""Account for private relay ingress separately from the receiving browser."""
import argparse
from pathlib import Path

from rtc_lab_audit import count,require,write_csv
from rtc_route_audit import read_batches
from rtc_path_audit import pair
import rtc_pulse_audit as pulse
from rtc_queue_meter import TARGET,TRIM,MAX,KINDS


def schedule(*,retest=False):
    if retest:
        # Retest W with the larger private receive queue in both policy arms.
        return [dict(x,slot='V'+x['slot'][1:],queue='B',contrast=x['arm']) for x in pulse.schedule()]
    # Hold the controller constant. Only the private queue size varies.
    names=('quiet','quiet_udp','quiet_udp','quiet')
    return [dict(slot=f'Q{i*4+n:02}',case=case,arm='B',group=str(i+1),queue=arm,contrast=arm)
            for i,case in enumerate(names) for n,arm in enumerate('ABBA',1)]


def inspect(lock,folders,*,retest=False):
    return read_batches(lock,folders,schedule(retest=retest),('rtc_path_lab.py','rtc_path_lab.cjs',
        'rtc_path_audit.py','rtc_path_proof.js','rtc_path_proof.py','rtc_pulse_lab.py',
        'rtc_pulse_lab.cjs','rtc_pulse_audit.py','rtc_loop_worker.py','rtc_queue_meter.py',
        'rtc_queue_audit.py'))


def account(raw,queue):
    duration=raw['duration_us']
    require(count(duration) and 2_800_000<=duration<=20_000_000,'timing')
    require(queue in ('A','B') and raw['arm']==queue and count(raw['before']) and
            count(raw['actual']) and 0<raw['before']<TARGET and
            raw['actual']==(TARGET if queue=='B' else raw['before']),'private_queue')
    require(all(count(raw[k]) for k in ('errors','unmatched','total')) and
            raw['errors']==raw['unmatched']==0 and 0<raw['total']<=MAX,'unmatched')
    summary=dict(before=raw['before'],actual=raw['actual'],duration_us=duration)
    total=0
    blocks=[]
    for kind in KINDS:
        items=raw[kind]
        require(isinstance(items,list) and (kind=='repair' or len(items)>=100),'stream')
        submitted=missing=initial=second=other=tail=tail_missing=peak=largest=0
        last_first=-1
        for seq,item in enumerate(items,1):
            require(isinstance(item,list) and len(item)==6 and all(count(t) for t in item),'block')
            begin,end,n,size,arrived,wait=item
            require(last_first<=begin<=end<=duration and 0<n<=MAX and arrived<=n and
                    n*12<=size<=n*16384 and wait<=duration-begin and (arrived or wait==0),'packet')
            last_first=begin
            total+=n
            delta=n-arrived
            if end>duration-TRIM*1000:
                band='tail'
                tail+=n
                tail_missing+=delta
            else:
                submitted+=n
                missing+=delta
                peak=max(peak,wait)
                largest=max(largest,size)
                if begin<250000:
                    initial+=delta
                    band='start'
                elif 1750000<=begin<2250000:
                    second+=delta
                    band='second'
                else:
                    other+=delta
                    band='other'
            blocks.append(dict(stream=kind,unit=seq,begin_us=begin,end_us=end,span_us=end-begin,
                        submitted=n,bytes=size,arrived=arrived,missing=delta,max_wait_us=wait,band=band))
        info=dict(submitted=submitted,missing=missing,initial=initial,second=second,other=other,
                  tail=tail,tail_missing=tail_missing,peak_us=peak,largest_bytes=largest)
        summary.update({kind+'_'+k:v for k,v in info.items()})
    require(total==raw['total'] and summary['audio_submitted']>=100 and
            summary['video_submitted']>=100 and min(t['begin_us']for t in blocks)==0,'total')
    return summary,blocks


def analyze(plan,packet):
    row,legs,events=pulse.analyze(plan,packet)
    if not legs:
        return row,[],[],[]
    data=packet['data']
    series=[]
    try:
        require(data['queue']==plan['queue'] and len(legs)==len(data['legs'])==2,'label')
        for entry,leg in zip(data['legs'],legs):
            meter=entry.get('ingress')
            if leg['route']=='direct':
                require(meter is None,'direct')
                continue
            summary,blocks=account(meter,plan['queue'])
            require(entry['turn']['outbound']>=sum(b['arrived'] for b in blocks),'forwarded')
            leg.update(summary)
            series.extend(dict(leg=leg['leg'],route=leg['route'],**t) for t in blocks)
        relay=[x for x in legs if 'before' in x]
        require(relay and len({t['before']for t in relay})==1,'different_socket')
        row.update(before=relay[0]['before'],actual=relay[0]['actual'])
        for name in ('video_submitted','video_missing','audio_missing','repair_missing','video_tail_missing',
                     'video_initial','video_second','video_other','video_loss','audio_loss','later'):
            row[name]=sum(t[name] for t in relay)
        return row,legs,events,series
    except (ValueError,KeyError,TypeError,IndexError,OverflowError) as exc:
        row.update(state='invalid',reason=str(exc)[:36])
        return row,[],[],[]


def groups(rows):
    for g in pair([dict(x,arm=x['contrast'])for x in rows]):
        block=[x for x in rows if x['group']==g['group']]
        if g['state']=='paired' and len({x['before']for x in block})!=1:
            g=dict(group=g['group'],case=g['case'],first=g['first'],last=g['last'],state='different')
        if g['state']=='paired':
            for side in 'AB':
                for key in ('video_submitted','video_missing','video_initial','video_second','video_other',
                            'audio_missing','repair_missing','video_tail_missing','video_loss','audio_loss',
                            'later','cancelled','pulse_vote'):
                    g[key+'_'+side]=sum((x[key] or 0) for x in block if x['contrast']==side)
        yield g


def audit(lock,folders,dest,*,retest=False):
    rows,legs,events,blocks=[],[],[],[]
    for p,q in inspect(lock,folders,retest=retest):
        row,media,observed,trace=analyze(p,q)
        rows.append(row)
        legs.extend(dict(p,**item)for item in media)
        events.extend(dict(p,**item)for item in observed)
        blocks.extend(dict(p,**item)for item in trace)
    comparisons=list(groups(rows))
    dest.mkdir(exist_ok=False)
    for name,table in [('runs',rows),('sessions',legs),('probes',events),('units',blocks),
                       ('pairs',comparisons)]:
        if table:
            write_csv(dest/f'{name}.csv',table)
    return rows,legs,events,blocks,comparisons


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('lock',type=Path)
    cli.add_argument('dest',type=Path)
    cli.add_argument('folders',type=Path,nargs='+')
    cli.add_argument('--retest',action='store_true')
    args=cli.parse_args()
    rows,legs,events,blocks,comparisons=audit(args.lock,args.folders,args.dest,retest=args.retest)
    print(sum(r['state']=='measured'for r in rows),'measured',
          sum(g['state']=='paired'for g in comparisons),'paired')
