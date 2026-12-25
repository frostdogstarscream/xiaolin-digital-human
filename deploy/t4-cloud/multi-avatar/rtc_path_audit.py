"""Verify a working media path separately from a disposable standby proof."""
from rtc_lab_audit import require,count,number,write_csv
from rtc_route_audit import Leg,read_batches,validate_media


SCENARIOS=('allocation','binding','alternate','restore','direct','interrupt')


def scenario(name,arm):
    require(name in SCENARIOS and arm in ('A','B') and (name!='interrupt' or arm=='B'),'scenario')
    direct=Leg('direct',1)
    udp=Leg('udp',1)
    fallback=(Leg('udp',1,block=True),Leg('tcp',2))
    both=(Leg('direct',1,block=True),Leg('udp',2,block=True),Leg('tcp',3))
    if name=='allocation':
        return (Leg('tcp',2,probes=('relay',)*2),)+(fallback if arm=='A' else ())
    if name=='binding':
        return (Leg('tcp',2,probes=('direct',)*2),)+(both if arm=='A' else ())
    if name=='alternate':
        return (Leg('tcp',2,probes=('direct',)*2),)+((both[0],Leg('udp',2)) if arm=='A' else (udp,))
    if name=='restore':
        return (Leg('tcp',2,probes=('relay',)*2),Leg('udp',1,probes=('cooldown','recovered','direct')),direct)
    if name=='interrupt':
        return (Leg('tcp',2,probes=('relay','interrupt')),)
    return (Leg('tcp',2,probes=('direct',)*2),direct)


def schedule():
    order=SCENARIOS[:-1]
    plans=[]
    for group,case in enumerate(order+order[::-1],1):
        for arm in 'ABBA':
            plans.append(dict(slot=f'P{len(plans)+1:02}',group=str(group),case=case,arm=arm))
        if group in (5,10):
            plans.append(dict(slot=f'P{len(plans)+1:02}',group='control',case='interrupt',arm='B'))
    return plans


def decision(case,arm,label):
    # Expected evidence, independently of whatever upgrade the client requested.
    if label=='cooldown':
        return None,[]
    tier=1 if label in ('relay','interrupt') else 0
    if arm=='A':
        return tier,[]
    if label=='interrupt':
        return None,[(1,'ineligible')]
    if case=='allocation':
        return None,[(1,'timeout')]
    if case=='binding':
        return None,[(0,'timeout'),(1,'timeout')]
    if case=='alternate':
        return 1,[(0,'timeout'),(1,'confirmed')]
    return tier,[(tier,'confirmed')]


def confirm_probe(item,label,case,arm,expected_at,want_vote):
    inactive=label=='cooldown'
    direct=None if inactive else label in ('direct','recovered')
    allocation=direct is False and arm=='A'
    require(item['label']==label and item['at']==expected_at and item['live'] is True
            and item['speech'] is (label=='interrupt') and item['media']==0
            and item['direct'] is direct and item['udp'] is (True if allocation else None),'candidate_probe')
    require(count(item['bindings']) and (item['bindings']>0)==(direct is True)
            and count(item['allocations']) and (item['allocations']>0)==allocation,'allocation')
    vote,steps=decision(case,arm,label)
    expected=vote if want_vote else None
    require(item['vote']==expected and (expected is None or count(item['vote'])),'promotion')
    require(len(item['checks'])==len(steps) and count(item['spent']) and count(item['frames']),'checks')
    answers=[]
    for step,(tier,reason) in zip(item['checks'],steps):
        require(count(step['tier']) and step['tier']==tier and step['ok'] is (reason=='confirmed')
                and step['reason']==reason and count(step['ms']) and step['ms']<=item['spent']+1,'receipt')
        if reason=='timeout':
            require(step['ms']>=2490,'timeout')
        elif reason=='confirmed':
            require(step['ms']<=2500,'late')
        answers.append(dict(tier=tier,blocked=reason=='timeout'))
    relay=item['turn']
    require(all(count(relay[k]) for k in ('allocations','permits','inbound','outbound',
            'from_peer_bytes','bindings')) and relay['rejected']==relay['overflow']==0,'relay')
    if any(tier==1 for tier,_ in steps):
        require(relay['allocations']>0,'udp_allocation')
        if (1,'confirmed') in steps:
            require(all(relay[k]>0 for k in ('permits','bindings','inbound','outbound','from_peer_bytes')),
                    'return_channel')
        if (1,'timeout') in steps:
            require(relay['permits']>0 and relay['inbound']>0 and relay['outbound']==0,'blocked_relay')
    else:
        require(relay['allocations']==relay['inbound']==relay['outbound']==0,'extra_relay')
    timeout=any(b['blocked'] for b in answers)
    require(count(item['sink']) and (item['sink']>0)==timeout,'outage')
    if timeout:
        require(item['frames']>0,'old_stream')
    return expected,answers


def check(data,case,arm):
    require(data['arm']==arm and data['sockets']==1,'signaling')
    entries=scenario(case,arm)
    answers=[]
    def votes(entry,probes,now):
        require(len(entry.probes)==len(probes),'probes')
        result=None
        for pos,(label,item) in enumerate(zip(entry.probes,probes)):
            now+=90000 if label=='recovered' else 30000
            result,actual=confirm_probe(item,label,case,arm,now,pos==len(probes)-1)
            answers.extend(actual)
        return now,result
    legs,probe_rows=validate_media(data,case,entries,votes)
    receipt=data['proof']
    require(receipt['answers']==answers and receipt['errors']==receipt['failed']==receipt['pending']==
            receipt['denied']==0 and count(receipt['late']) and receipt['late']<=len(answers) and
            all(count(receipt[k]) and receipt[k]==len(answers) for k in
                ('requests','started','opened','completed','closed')),'lifetime')
    observations=[]
    verified=0
    for n,leg in enumerate(data['legs'],1):
        for i,probe in enumerate(leg.get('probes',[])):
            left,right=leg['samples'][i:i+2]
            elapsed=right['at']-left['at']
            require(elapsed+20>=probe['spent'] and right['frames']-left['frames']>=probe['frames'],'timeline')
            if probe['spent']>=1000:
                require(right['audio']['received']>left['audio']['received'] and
                        right['video']['decoded']>left['video']['decoded'],'old_media')
            checks=probe['checks']
            verified+=sum(int(op['ok']) for op in checks)
            observations.append(dict(leg=n,route=leg['expected'],position=i+1,label=probe['label'],
                    at=probe['at'],vote=probe['vote'],probe_ms=probe['spent'],frames=probe['frames'],
                    sampled_ms=elapsed,decoded=right['video']['decoded']-left['video']['decoded'],
                    audio_packets=right['audio']['received']-left['audio']['received'],
                    frozen=right['video']['frozen']-left['video']['frozen'],
                    dropped=right['video']['dropped']-left['video']['dropped'],
                    compensated=right['audio']['concealed']-left['audio']['concealed'],
                    sink=probe['sink'],bindings=probe['bindings'],allocations=probe['allocations'],
                    udp_allocations=probe['turn']['allocations'],udp_out=probe['turn']['outbound'],
                    udp_in=probe['turn']['inbound'],
                    **{f'probe_{step["tier"]}_{k}':step[k] for step in checks for k in ('reason','ms')}))
    require(receipt['replied']==verified and len(probe_rows)==len(observations),'verified')
    return legs,observations


def inspect(lock,folders):
    return read_batches(lock,folders,schedule(),('rtc_path_lab.py','rtc_path_lab.cjs',
                      'rtc_path_proof.py','rtc_path_proof.js','rtc_path_audit.py'))


def analyze(p,packet,*,checker=check):
    row=dict(p,state='missing')
    if packet is None:
        return row,[],[]
    data=packet['data']
    row.update(digest=packet['digest'],start=packet['start'],seconds=packet['elapsed'])
    if packet['rc'] or 'error' in data:
        row.update(state='failed',reason=(data.get('legs') or [{}])[-1].get('stage','boot'))
        if 'sample_fault' in data:
            from rtc_loop_worker import SampleFailed
            row.update(sample_fault=SampleFailed(data['sample_fault']).code)
        return row,[],[]
    try:
        require('sample_fault' not in data,'read_failure')
        gpu,use,free=packet['gpu']
        require('RTX 4090' in gpu and count(use) and use<=25 and count(free) and free>=8192,'hardware')
        require(packet['stderr']==0 and number(packet['start']) and number(packet['elapsed']),'worker')
        row.update(gpu=gpu,use=use,free=free,**{k:data[k] for k in ('browser','python','aiortc','av','aioice','aiohttp')})
        legs,observations=checker(data,p['case'],p['arm'])
        row.update(state='measured',legs=len(legs),blocked=sum(t['blocked'] for t in legs),
                   wait=sum(t.get('blocked_ms',0) for t in legs),
                   freezes=sum(t.get('freezes',0) for t in legs),dropped=sum(t.get('dropped',0) for t in legs),
                   checked=data['proof']['opened'],confirmed=data['proof']['replied'],late=data['proof']['late'],
                   probes=sum(t['probe_ms'] for t in observations),preserved=sum(t['frames'] for t in observations),
                   switches=sum(t['vote'] is not None for t in observations),
                   final=legs[-1]['route'],primary=legs[0]['fps'])
        return row,legs,observations
    except (ValueError,TypeError,KeyError,IndexError,OverflowError) as exc:
        row.update(state='invalid',reason=str(exc)[:36])
        return row,[],[]


def pair(rows):
    from statistics import median
    groups={}
    for r in rows:
        if r['group']!='control':
            groups.setdefault(r['group'],[]).append(r)
    for name,block in groups.items():
        require([r['arm']for r in block]==list('ABBA') and len({r['case']for r in block})==1,'group')
        result=dict(group=name,case=block[0]['case'],first=block[0]['slot'],last=block[-1]['slot'],state='incomplete')
        if all(r['state']=='measured' for r in block):
            if all(len({r[k]for r in block})==1 for k in ('browser','gpu','python','aiortc','aioice','av','aiohttp')):
                result['state']='paired'
                for arm in 'AB':
                    cohort=[r for r in block if r['arm']==arm]
                    for key in ('blocked','wait','switches','probes','preserved','freezes','dropped'):
                        result[key+'_'+arm]=sum(r[key] for r in cohort)
                    result['fps_'+arm]=round(median(r['primary']for r in cohort),3)
            else:
                result['state']='different'
        yield result


def audit(lock,folders,dest):
    runs,legs,probes=[],[],[]
    for p,packet in inspect(lock,folders):
        row,items,observations=analyze(p,packet)
        runs.append(row)
        legs.extend(dict(p,**item) for item in items)
        probes.extend(dict(p,**obs) for obs in observations)
    groups=list(pair(runs))
    dest.mkdir(exist_ok=False)
    for key,table in [('runs',runs),('sessions',legs),('probes',probes),('pairs',groups)]:
        if table:
            write_csv(dest/f'{key}.csv',table)
    return runs,legs,probes,groups


if __name__=='__main__':
    import argparse
    from pathlib import Path
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('lock',type=Path)
    parser.add_argument('dest',type=Path)
    parser.add_argument('folders',type=Path,nargs='+')
    args=parser.parse_args()
    rows,legs,probes,groups=audit(args.lock,args.folders,args.dest)
    print(sum(r['state']=='measured' for r in rows),'measured',sum(g['state']=='paired' for g in groups),'paired')
