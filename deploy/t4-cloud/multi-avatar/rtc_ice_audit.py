"""Audit only deidentified ICE milestones; never infer a path from a requested URL."""
import csv
import json

from rtc_lab_audit import require,count,number,write_csv
from rtc_route_audit import read_batches,check


def probes(reverse):
    block=[('tcp',False),('udp',False),('tcp',False),('tcp',False),
           ('tcp',True),('tcp',False),('tcp',False),('tcp',False),('udp',False)]
    if reverse:
        block.reverse()
    return [dict(n=n,kind=k,retire=r) for n,(k,r) in enumerate(block*4,1)]


def schedule():
    names=('normal','reverse','media','reverse','normal','media',
           'normal','reverse','media','reverse','normal','media')
    return [dict(slot=f'I{n:02}',case=kind) for n,kind in enumerate(names,1)]


def observation(item,kind,retire,*,media=False):
    """Classify by observed boundary, retaining unexpected candidate failures."""
    trace=item['trace']
    require(item['tier']==('direct','udp','tcp').index(kind),'selection')
    require(all(count(trace[k]) for k in ('ms','lines','allocated','relay','host','other','end'))
            and trace['overflow']==0,'trace')
    for key in ('local','first','gathering','completed'):
        value=trace[key]
        require(value is None or count(value) and value<=trace['ms']+2,'timing')
    require(trace['local'] is not None and trace['gathering'] is not None,'description')
    errors=trace['errors']
    require(isinstance(errors,list) and len(errors)<=12 and all(
        count(t) and t<=trace['ms'] and count(code) and code<=999 for t,code in errors),'error')
    network=item['listeners'] if media else item
    for k in ('udp','tcp'):
        counters=network[k]
        require(all(count(counters[key]) for key in ('accepts','requests','responses','allocations','retired',
                'outbound','inbound','rejected','overflow')) and not counters.get('close_timeout'),'relay')
        if kind!=k or not media:
            require(counters['outbound']==counters['inbound']==0,'unexpected_media')
        if kind!=k:
            require(counters['requests']==counters['allocations']==counters['accepts']==0,'unused_relay')
    relay=network['udp' if kind=='udp' else 'tcp']
    if retire:
        require(kind=='tcp' and relay['accepts']==relay['retired']>0
                and relay['requests']==relay['responses']==relay['allocations']==0,'retire')
    else:
        require(relay['retired']==0,'retire')
    if trace['success'] is True:
        require(trace['reason']=='ok' and trace['first'] is not None and trace['lines']>0
                and item['relay'] is (kind!='direct'),'result')
        if kind=='direct':
            require(trace['host'] and trace['relay']==trace['allocated']==0,'direct')
        else:
            require(trace['relay']>0 and trace['allocated']==trace['lines'] and
                    trace['host']==trace['other']==0 and relay['allocations']>0 and relay['requests']>=2
                    and relay['responses']>=2 and (kind=='udp' or relay['accepts']>0),'allocation')
        stage='candidate'
    else:
        require(trace['success'] is False and trace['reason']=='empty' and item['relay'] is False
                and trace['first'] is None and trace['lines']==trace['relay']==trace['allocated']==0,'empty')
        if retire:
            stage='retired'
        elif kind=='tcp' and not relay['accepts']:
            stage='before_accept'
        elif not relay['requests']:
            stage='before_allocate'
        elif not relay['allocations']:
            stage='during_allocate'
        else:
            stage='after_allocate'
    return dict(kind=kind,retire=int(retire),state=stage,local=trace['local'],gathering=trace['gathering'],
                first=trace['first'],complete=trace['completed'],ms=trace['ms'],events=trace['relay']+trace['host'],
                candidates=trace['lines'],accepts=relay['accepts'],requests=relay['requests'],
                allocations=relay['allocations'],responses=relay['responses'],rejects=relay['rejected'],
                errors=len(errors),codes=' '.join(str(code) for _,code in errors))


def verify(data,mode):
    require(data['scenario']==data['mode']==mode and data['scriptErrors']==data['external']==0
            and data['released'] is True,'browser')
    events=[]
    if mode=='media':
        legs,_=check(dict(data,scenario='allocation'),'allocation')
        for i,leg in enumerate(data['legs'],1):
            row=observation(leg,leg['expected'],False,media=True)
            require(row['state']=='candidate','media')
            events.append(dict(n=i,**row))
        return events,legs
    expected=probes(mode=='reverse')
    require(len(expected)==len(data['steps']),'size')
    for step,item in zip(expected,data['steps']):
        require(all(item[k]==v for k,v in step.items()) and item['stage']=='done'
                and item['closed'] is True,'order')
        row=observation(item,step['kind'],step['retire'])
        require(step['retire']==(row['state']=='retired'),'condition')
        events.append(dict(n=step['n'],**row))
    return events,[]


def audit(lock,batches,dest):
    trials=read_batches(lock,batches,schedule(),('rtc_ice_lab.py','rtc_ice_lab.cjs','rtc_ice_audit.py'))
    rows,events,sessions=[],[],[]
    for plan,packet in trials:
        row=dict(plan,state='missing')
        rows.append(row)
        if not packet:
            continue
        data=packet['data']
        row.update(digest=packet['digest'],elapsed=packet['elapsed'])
        if packet['rc'] or 'error' in data:
            recent=(data.get('legs') or data.get('steps') or [{}])[-1]
            row.update(state='failed',stage=recent.get('stage','boot'))
            continue
        try:
            gpu,use,free=packet['gpu']
            require('RTX 4090' in gpu and count(use) and use<=25 and count(free) and free>=8192,'hardware')
            require(packet['stderr']==0 and number(packet['start']) and number(packet['elapsed']),'worker')
            row.update(gpu=gpu,use=use,free=free,**{k:data[k] for k in ('browser','python','aiortc','av','aioice')})
            records,media=verify(data,plan['case'])
            row.update(state='measured',records=len(records),injected=sum(r['retire'] for r in records),
                       unexpected=sum(x['state'] not in ('retired','candidate') for x in records))
            events.extend(dict(plan,**item) for item in records)
            sessions.extend(dict(plan,**item) for item in media)
        except (ValueError,TypeError,KeyError,IndexError,OverflowError) as exc:
            row.update(state='invalid',reason=str(exc)[:36])
    dest.mkdir(exist_ok=False)
    for key,table in [('runs',rows),('gather',events),('sessions',sessions)]:
        if table:
            write_csv(dest/f'{key}.csv',table)
    return rows,events,sessions


if __name__=='__main__':
    import argparse
    from pathlib import Path
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('lock',type=Path)
    parser.add_argument('dest',type=Path)
    parser.add_argument('batches',nargs='+',type=Path)
    args=parser.parse_args()
    r,obs,_=audit(args.lock,args.batches,args.dest)
    print(sum(t['state']=='measured' for t in r),'measured,',len(obs),'checks')
