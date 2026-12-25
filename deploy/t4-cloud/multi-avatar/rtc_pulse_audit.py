"""Registered standby state pulses on a connected, disposable loopback peer."""
from rtc_lab_audit import count,number,require,write_csv
from rtc_route_audit import Leg,read_batches,validate_media
from rtc_path_audit import confirm_probe,pair


CASES=('quiet','wake','speech','visibility','between','quiet_udp')
DURING=('wake','speech','visibility')


def scenario(name,arm):
    require(arm in ('A','B') and name in CASES,'plan')
    udp=name in ('speech','between','quiet_udp')
    rounds=2
    if arm=='B':
        rounds=4 if name in DURING else 3 if name=='between' else 2
    return (Leg('tcp',2,probes=(('relay' if udp else 'direct'),)*rounds),
            Leg('udp' if udp else 'direct',1))


def schedule():
    rows=[]
    for i,name in enumerate(CASES+CASES[::-1],1):
        for arm in 'ABBA':
            rows.append(dict(slot=f'W{len(rows)+1:02}',case=name,arm=arm,group=str(i)))
    return rows


def interrupted(item,tier,at):
    # The cancellation may preempt the browser's very first UDP allocation.
    # A response was sent on the control socket, not on the data channel.
    require(item['at']==at and item['live'] is True and item['speech'] is False and
            item['direct'] is (tier==0) and item['udp'] is None and item['vote'] is None and
            count(item['bindings']) and (item['bindings']>0)==(tier==0) and
            item['media']==item['allocations']==item['sink']==0,'event')
    require(len(item['checks'])==1 and count(item['spent']) and count(item['frames']),'checks')
    check=item['checks'][0]
    require(count(check['tier']) and check['tier']==tier and check['ok'] is False and
            check['reason']=='ineligible' and count(check['ms']) and check['ms']<=item['spent']+1,'cancel')
    relay=item['turn']
    require(count(relay['allocations']) and relay['allocations']<=tier and
            all(relay[k]==0 for k in ('permits','outbound','inbound','from_peer_bytes','rejected','overflow')),
            'no_traffic')
    return None,[dict(tier=tier,blocked=False)]


def check(data,case,arm):
    require(data.get('backend')=='selector' and data.get('loopFaults')==[],'fixture')
    require(data['arm']==arm and data['sockets']==1,'socket')
    entries=scenario(case,arm)
    answers=[]
    tier=int(entries[1].tier=='udp')
    def inspect(entry,probes,now):
        require(len(entry.probes)==len(probes),'cycles')
        result=None
        for pos,(label,item) in enumerate(zip(entry.probes,probes),1):
            during=pos==2 and case in DURING
            after=pos==1 and case=='between'
            phase='answer' if during else 'between' if after else 'none'
            require(item['phase']==phase and item['pulse']==(case if during or after else 'none') and
                    count(item['pulseMicros']) and item['pulseMicros']<75000 and item['label']==label
                    and (phase!='none' or item['pulseMicros']==0),'pulse')
            now+=30000
            if arm=='B' and during:
                result,actual=interrupted(item,tier,now)
            else:
                # Both sides require an end-to-end receipt, including arm A.
                result,actual=confirm_probe(item,label,'direct','B',now,pos==len(probes))
            answers.extend(actual)
        return now,result
    legs,_=validate_media(data,case,entries,inspect)
    observations=[]
    for i,item in enumerate(data['legs'][0]['probes'],1):
        op,=item['checks']
        left,right=data['legs'][0]['samples'][i-1:i+1]
        require(right['at']-left['at']+20>=item['spent'] and
                right['frames']-left['frames']>=item['frames'],'ordering')
        observations.append(dict(position=i,phase=item['phase'],pulse=item['pulse'],us=item['pulseMicros'],
            at=item['at'],tier=op['tier'],result=op['reason'],vote=item['vote'],
            probe_ms=item['spent'],data_ms=op['ms'],frames=item['frames'],allocations=item['turn']['allocations'],
            sampled_ms=right['at']-left['at'],decoded=right['video']['decoded']-left['video']['decoded'],
            packets=right['audio']['received']-left['audio']['received']))
    totals=data['proof']
    require(totals['answers']==answers and totals['errors']==totals['failed']==totals['pending']==totals['denied']==0
            and count(totals['late']) and totals['late']<=len(answers)
            and totals['replied']==sum(r['result']=='confirmed' for r in observations)
            and all(count(totals[k]) and totals[k]==len(answers)
                    for k in ('requests','started','opened','completed','closed')),'finished')
    return legs,observations


def inspect(lock,folders):
    return read_batches(lock,folders,schedule(),('rtc_path_lab.py','rtc_path_lab.cjs','rtc_path_audit.py',
                'rtc_path_proof.js','rtc_path_proof.py','rtc_pulse_lab.py','rtc_pulse_lab.cjs','rtc_pulse_audit.py','rtc_loop_worker.py'))


def analyze(plan,packet):
    from rtc_path_audit import analyze as analyze_path
    row,legs,events=analyze_path(plan,packet,checker=check)
    if events:
        row.update(pulse_vote=int(events[1]['vote'] is not None) if plan['case'] in DURING+('between',) else None,
                   final_vote=events[-1]['position'],cancelled=sum(x['result']=='ineligible' for x in events))
    return row,legs,events


def audit(lock,folders,dest):
    rows,legs,events=[],[],[]
    for plan,packet in inspect(lock,folders):
        row,media,observed=analyze(plan,packet)
        rows.append(row)
        legs.extend(dict(plan,**item) for item in media)
        events.extend(dict(plan,**item) for item in observed)
    groups=list(pair(rows))
    for g in groups:
        if g['state']=='paired':
            for arm in 'AB':
                block=[r for r in rows if r['arm']==arm and r['group']==g['group']]
                g['cancelled_'+arm]=sum(r['cancelled'] for r in block)
                if g['case'] in DURING+('between',):
                    g['pulse_votes_'+arm]=sum(r['pulse_vote'] for r in block)
    dest.mkdir(exist_ok=False)
    for key,table in [('runs',rows),('sessions',legs),('probes',events),('pairs',groups)]:
        if table:
            write_csv(dest/f'{key}.csv',table)
    return rows,legs,events,groups


if __name__=='__main__':
    import argparse
    from pathlib import Path
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('lock',type=Path)
    cli.add_argument('dest',type=Path)
    cli.add_argument('folders',type=Path,nargs='+')
    args=cli.parse_args()
    rows,legs,probes,groups=audit(args.lock,args.folders,args.dest)
    print(sum(r['state']=='measured' for r in rows),'measured',sum(g['state']=='paired'for g in groups),'paired')
