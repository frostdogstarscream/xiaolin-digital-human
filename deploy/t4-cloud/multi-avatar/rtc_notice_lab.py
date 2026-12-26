"""Isolated notice experiment. See avatar-engine-rtc-b4175.md. Windows lab only."""
import asyncio
import hashlib
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import rtc_lab_series as kit
from rtc_lab_audit import require, summarize
from rtc_lab_guard import capture, start

HERE = Path(__file__).resolve().parent
MODES = ('direct','udp','tcp','weak')


def plan(recheck=False):
    rows = []
    if recheck:
        for series,delay,order in [('pilot',300,'AB'),('early1',300,'ABBA'),('late1',2400,'BAAB'),
                                   ('early2',300,'BAAB'),('late2',2400,'ABBA')]:
            for policy in order:
                rows.append(dict(slot=f'RR{len(rows):02}',series=series,mode='weak',
                                 arm='B',delay=delay,policy=policy))
        return rows
    for series, delay, order in [('pilot',300,'AB'),('early',300,'ABBA'),('late',2400,'BAAB')]:
        for mode in MODES:
            for arm in order:
                rows.append(dict(slot=f'W{len(rows):02}',series=series,mode=mode,arm=arm,delay=delay))
    return rows


def names(recheck=False):
    extra = {'rtc_notice_recheck.cjs'} if recheck else set()
    return sorted(kit.BASE - {'year.pcm'} | extra | {'rtc_lab_series.py','rtc_lab_guard.py',
                  'rtc_notice_lab.py','rtc_notice_lab.cjs','rtc_media_grace.js','rtc_snapshot_diagnostics.cjs'})


def arguments(item):
    require(item in plan()+plan(True),'Unregistered notice trial')
    return SimpleNamespace(clip=None,card=HERE/'card.mp4',mode=item['mode'],arm='slice',
                           duration=14,profile=None,fixture=None,variant=None)


def verify(recheck=False):
    pins = json.loads((HERE/'pins.json').read_bytes())
    require(sorted(pins)==names(recheck),'Trial inventory')
    require(pins['card.mp4']==kit.MEDIA['card.mp4'],'Card')
    require(all(hashlib.sha256((HERE/name).read_bytes()).hexdigest()==pin
                for name,pin in pins.items()),'File digest')
    return pins


def worker(item):
    debug = start()
    try:
        verify('policy' in item)
        from rtc_lab import run
        record = asyncio.run(run(arguments(item),debug,notice=item))
        debug['stage'] = 'released'
        kit.screening(record)
        raw = json.dumps(record,separators=(',',':'),allow_nan=False)
    except Exception as exc:
        import traceback
        print(json.dumps(dict(stage=debug['stage'],error=type(exc).__name__,
                              where=[f'{Path(t.filename).name}#{t.lineno}'
                                     for t in traceback.extract_tb(exc.__traceback__)[-4:]])),flush=True)
        sys.exit(1)
    print(raw,flush=True)
    debug['stage'] = 'written'


def execute(item):
    arguments(item)
    pins = verify('policy' in item)
    gpu = kit.gpu()
    begin = time.time()
    data = capture([sys.executable,'-B','-X','utf8',__file__,item['slot']],cwd=HERE,timeout=60)
    result = dict(item=item,files=pins,gpu=gpu,start=round(begin,3),
                  elapsed=round(time.time()-begin,3),**data)
    kit.screening(result)
    return result


def native(row,expected):
    require(row['relay']==expected,'Relay proof')
    d = row['detail']
    fields = dict(transports=1,dtls='connected',nominated=True,pair='succeeded',
                  sent='positive',received='positive',peer='connected',local='udp',remote='udp')
    require(row['issues']==[k for k,v in fields.items() if d[k]!=v],'Native trace')
    return len(row['issues'])>0


def live(row):
    return row['peer']=='connected' and row['ice'] in ('connected','completed')


def decision(item,n):
    require(n['arm']==item['arm'] and n['delay']==item['delay'] and
            abs(n['begin']-item['delay'])<=120 and abs(n['changed']-1700)<=120 and
            abs(n['duration']-10000)<=120,'Notice timing')
    require(n['restored'] is True and n['end'] is True and
            all(live(n[k]) for k in ('initial','before')) and
            all(live(x) for x in n['transitions']),'Peer state')
    events,trace,reads = n['events'],n['trace'],n['reads']
    require(len(events)<=1 and len(trace)<=64 and len(reads)==n['finalReads']<=16,'Record count')
    event = events[0] if events else None
    if event is not None:
        require(live(event) and event['frames']>0 and 5980<=event['at']<=n['duration'],'Expiry')
    reason = ''
    change = None
    if item['arm']=='A':
        require(event is not None and event['at']<=6250 and not trace and not reads,'Control')
    else:
        labels = [x['event'] for x in trace]
        require(labels and labels[0]=='start' and labels.count('start')==1 and
                labels[-1]==('expire' if event else 'restored') and
                labels.count('expire')==labels.count('reject')==int(event is not None) and
                labels.count('extended')<=1 and labels.count('restored')==int(event is None) and
                all(a['at']<=b['at'] for a,b in zip(trace,trace[1:])),'Trace')
        if event is not None:
            require(labels[-2]=='reject' and abs(trace[-1]['at']-event['at'])<=20,'Rejection')
            reason = trace[-2]['reason']
            require(bool(reason),'Reason')
        else:
            require(abs(trace[-1]['at']-n['duration'])<=20 and labels.count('extended')==1 and
                    len(reads)==labels.count('read')>=3,'Recovery')
        if 'extended' in labels:
            change = labels.index('extended')
            require(labels[:change].count('read')>=3,'Early extension')
    return dict(retained=int(not events),expiry_ms=event['at'] if event else None,
                last_frame_ms=event['lastFrame'] if event else None,reason=reason,
                extended=int(change is not None),reads=len(reads))


def review(item,r):
    a = arguments(item)
    require(isinstance(r,dict) and 'notice' in r and isinstance(r.get('samples'),list)
            and len(r['samples'])==15,'Missing notice')
    n = r['notice']
    try:
        metrics = summarize(r,dict(mode=a.mode,seconds=a.duration,config=a.arm))
        outcome = decision(item,n)
        route = 'tcp' if item['mode']=='weak' else item['mode']
        incomplete = sum(native(s['native'],route) for s in r['samples'])
        require(all(s['state']==s['native']['detail']['pair'] for s in r['samples']),'Same report')
        suspect = sum(native(s,route) for s in n['reads'] if 'end' in s)
        pending = sum('end' not in s for s in n['reads'])
        require(not pending or outcome['reason']=='read_timeout','Pending')
    except (TypeError,KeyError,IndexError) as exc:
        raise ValueError('Malformed evidence') from exc
    require(n.get('policy')==item.get('policy'),'Probe policy')
    if 'policy' not in item or item['policy']=='A':
        require('probe' not in n,'Unexpected recheck')
    return dict(**item,**outcome,native_flags=incomplete,read_flags=suspect,pending_reads=pending,
                **metrics)


if __name__=='__main__':
    selected, = [row for row in plan()+plan(True) if [row['slot']]==sys.argv[1:]]
    worker(selected)
