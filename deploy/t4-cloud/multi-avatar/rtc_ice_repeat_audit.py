"""One additional collection at most, exclusively for a private test listener."""
from rtc_ice_audit import observation
from rtc_lab_audit import count,number,require,write_csv
from rtc_route_audit import read_batches

WAITS={'A':1500,'B':375}
CAUSES={'connect','timeout','other','absent','allocate','address','auth','quota','policy','resolution'}


def schedule():
    names=('forward','reverse','forward')
    return [dict(slot=f'J{4*i+n:02}',case=f'{direction}-{arm}',arm=arm,group=str(i+1))
            for i,direction in enumerate(names) for n,arm in enumerate('ABBA',1)]


def design(mode):
    order,arm=mode.split('-')
    require(order in ('forward','reverse') and arm in WAITS,'condition')
    block=['natural']*64
    for i,condition in [(5,'once'),(21,'continual'),(37,'once'),(53,'continual')]:
        block[i]=condition
    if order=='reverse':
        block.reverse()
    return [dict(n=i,condition=x) for i,x in enumerate(block,1)]


def eligible(obs):
    """A test rule, not the production retry policy. No auth or delayed allocation."""
    trace=obs['trace']
    return (obs['closed'] is True and obs['tier']==2 and obs['relay'] is False and
            trace['success'] is False and trace['reason']=='empty' and not trace['overflow']
            and trace['completed'] is not None and trace['first'] is None and
            trace['host']==trace['other']==trace['relay']==trace['allocated']==trace['lines']==0
            and 0<len(trace['errors'])==len(trace['categories'])<=2
            and all(e[1]==701 for e in trace['errors'])
            and set(trace['categories'])<={'connect','timeout','other','absent','allocate'}
            and obs['tcp']['requests']==obs['tcp']['allocations']==obs['tcp']['rejected']==0
            and obs['tcp']['accepts']==obs['tcp']['retired'])


def verify(data,mode,*,selector=False):
    if selector or 'loopFaults' in data or 'backend' in data:
        require(data.get('backend')=='selector' and data.get('loopFaults')==[],'fixture')
    require(data['scenario']==mode and data['arm']==mode[-1] and data['released'] is True and
            data['scriptErrors']==data['external']==0,'environment')
    plan=design(mode)
    require(len(plan)==len(data['steps']),'positions')
    observations=[]
    for want,step in zip(plan,data['steps']):
        require(all(want[k]==step[k] for k in want) and count(step['band']) and
                2<=step['band']<=127 and count(step['wait']) and type(step['late']) is bool,'order')
        tries=step['attempts']
        require(len(tries) in (1,2),'attempt_cap')
        permitted=eligible(tries[0])
        if permitted:
            require(step['wait']>=WAITS[mode[-1]]-2 and (step['late'] or len(tries)==2),'backoff')
        else:
            require(len(tries)==1 and step['wait']==0 and not step['late'],'ineligible')
        require((len(tries)==2 and step['same'] is True and not step['late']) or
                (len(tries)==1 and step['same'] is None),'identity')
        for i,t in enumerate(tries,1):
            requested=step['condition']=='continual' or (step['condition']=='once' and i==1)
            retired=t['tcp']['retired']>0
            require(t['closed'] is True and (not retired or requested),'control')
            obs=observation(t,'tcp',retired)
            require(not requested or obs['state'] in ('before_accept','retired'),'control_received')
            trace=t['trace']
            require(len(trace['categories'])==len(trace['errors']) and set(trace['categories'])<=CAUSES,'category')
            observations.append(dict(want,band=step['band'],attempt=i,retire_expected=int(requested),
                  eligible=int(eligible(t)),retry=int(len(tries)>1 and i==1),late=int(step['late']),
                  wait=step['wait'] if i==1 else 0,classes=' '.join(trace['categories']),**obs))
    return observations


FILES=('rtc_ice_lab.py','rtc_ice_lab.cjs','rtc_ice_audit.py','rtc_ice_repeat.py','rtc_ice_repeat_audit.py')


def audit(lock,folders,dest,*,selector=False):
    rows,events,pairs=[],[],[]
    inputs=FILES+('rtc_loop_worker.py',) if selector else FILES
    for p,packet in read_batches(lock,folders,schedule(),inputs):
        row=dict(p,state='missing')
        rows.append(row)
        if not packet:
            continue
        row.update(digest=packet['digest'],elapsed=packet['elapsed'])
        data=packet['data']
        if packet['rc'] or data.get('error'):
            row.update(state='failed',records=len(data['steps']))
            continue
        try:
            gpu,use,free=packet['gpu']
            require('RTX 4090' in gpu and count(use) and use<=25 and count(free) and free>=8192,'hardware')
            require(packet['stderr']==0 and number(packet['start']) and number(packet['elapsed']),'worker')
            row.update(gpu=gpu,use=use,free=free,**{k:data[k] for k in ('browser','python','aiortc','av','aioice')})
            records=verify(data,p['case'],selector=selector)
            if selector:
                row.update(backend=data['backend'],loop_faults=len(data['loopFaults']))
            events.extend(dict(p,**r) for r in records)
            fresh=[r for r in records if r['attempt']==1]
            trials={(r['n'],r['attempt']):r for r in records}
            row.update(state='measured',attempts=len(records),repeated=len(records)-len(fresh),
                natural_failed=sum(r['condition']=='natural' and r['state']!='candidate' for r in fresh),
                natural_recovered=sum(r['condition']=='natural' and r['state']=='candidate' and
                                      r['attempt']==2 for r in records),
                missed=sum(r['retire_expected'] and not r['retire'] for r in records),
                transient_recovered=sum(r['condition']=='once' and r['retire'] and
                    trials.get((r['n'],2),{}).get('state')=='candidate' for r in fresh),
                continual_stopped=sum(r['condition']=='continual' and r['retire'] and
                    trials.get((r['n'],2),{}).get('state')=='retired' for r in fresh),
                late=sum(x['late'] for x in fresh))
        except (KeyError,IndexError,TypeError,ValueError,OverflowError) as exc:
            row.update(state='invalid',reason=str(exc)[:32])
    for i in range(0,len(rows),4):
        group=rows[i:i+4]
        paired=all(t['state']=='measured' and not t['missed'] and not t['late'] for t in group)
        paired=paired and all(len({t[k] for t in group})==1 for k in ('browser','gpu','python','aiortc','av','aioice'))
        result=dict(group=group[0]['group'],first=group[0]['slot'],last=group[-1]['slot'],
                    state='paired' if paired else 'unpaired')
        if paired:
            for arm in WAITS:
                for key in ('repeated','natural_failed','natural_recovered','transient_recovered','continual_stopped'):
                    result[key+'_'+arm]=sum(x[key] for x in group if x['arm']==arm)
        pairs.append(result)
    dest.mkdir(exist_ok=False)
    for name,table in [('runs',rows),('gather',events),('pairs',pairs)]:
        if table:
            write_csv(dest/f'{name}.csv',table)
    return rows,events,pairs


if __name__=='__main__':
    import argparse
    from pathlib import Path
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('lock',type=Path)
    cli.add_argument('dest',type=Path)
    cli.add_argument('batches',nargs='+',type=Path)
    cli.add_argument('--selector',action='store_true')
    args=cli.parse_args()
    cases,checks,groups=audit(args.lock,args.batches,args.dest,selector=args.selector)
    print(sum(r['state']=='measured'for r in cases),'measured,',len(checks),'gathers,',
          sum(r['state']=='paired'for r in groups),'paired')
