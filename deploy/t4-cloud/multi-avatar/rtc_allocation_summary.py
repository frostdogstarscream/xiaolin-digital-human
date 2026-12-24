"""Verify the independent 25 minute diagnostic. Never export raw heap traces."""
import hashlib
import json
from statistics import median

from rtc_allocation_probe import FILES, STEPS
from rtc_voice_experiment import audit

KEYS=set('traced_bytes peak_bytes overhead_bytes file_kib shared_kib data_kib anon_kib resident_kib '
         'threads other_bytes other_blocks site_count index elapsed_ms sample_ms'.split())


def positive(v):
    return type(v) is int and 0<=v<2**53


def summarize(records):
    samples,sites=[],[]
    if len(records)>len(STEPS):
        raise ValueError("Too many profile samples")
    for i,r in enumerate(records):
        if (not isinstance(r,dict) or r.keys()!=KEYS|{'sites'}
                or not all(positive(r[k]) for k in KEYS) or r['index']!=i
                or not 0<=r['elapsed_ms']-STEPS[i]*1000<=10000 or
                r['traced_bytes']>r['peak_bytes'] or
                not isinstance(r['sites'],list) or len(r['sites'])!=min(r['site_count'],96)):
            raise ValueError("Invalid sample or late capture")
        samples.append({k:v for k,v in r.items() if k!='sites'})
        seen=set()
        for a in r['sites']:
            if (not isinstance(a,list) or len(a)!=4 or not all(positive(v) for v in a)
                    or a[0]>=len(FILES) or a[1]>=100000 or not a[0] and a[1] or
                    not a[3] or (a[0],a[1]) in seen):
                raise ValueError("Unexpected allocation site")
            group,line,size,count=a
            seen.add((group,line))
            sites.append(dict(index=i,module=FILES[group],line=line,size=size,blocks=count))
    results=[]
    if len(records)==len(STEPS):
        # A line that drops out of the top-N list is unknown, not zero.
        for key in {(s['module'],s['line']) for s in sites}:
            a=[s for s in sites if (s['module'],s['line'])==key]
            item=dict(module=key[0],line=key[1],visible=len(a),bytes_delta=None,blocks_delta=None,
                      median_bytes_per_min=None,median_blocks_per_min=None)
            if len(a)==len(samples):
                for k,name in [('size','bytes'),('blocks','blocks')]:
                    item[name+'_delta']=a[-1][k]-a[0][k]
                    item['median_'+name+'_per_min']=round(median((a[j][k]-a[i][k])*60000/
                        (samples[j]['elapsed_ms']-samples[i]['elapsed_ms'])
                        for i in range(len(a)) for j in range(i+1,len(a))),3)
            results.append(item)
        results.sort(key=lambda s:(s['bytes_delta'] is None,-(s['bytes_delta'] or 0),s['module'],s['line']))
    return samples,sites,results


def audit_heap(source,plans):
    tables=audit(source,plans,'WLAN')
    attempts=[json.loads(s) for s in (source/'ab.jsonl').read_bytes().splitlines()]
    for p,r,w in zip(plans,tables['runs'],attempts,strict=True):
        digest=hashlib.sha256((source/'port.cjs').read_bytes()).hexdigest()
        if (p.get('config')!='b4slice' or p.get('mode')!='memory' or
                p.get('standby_seconds')!='1500' or w.get('harness')!=digest or p.get('harness')!=digest or
                w.get('stats',{}).get('ram_trace') is not True):
            raise ValueError("Unexpected memory experiment")
        samples,sites,results=summarize(w['stats']['allocations'])
        for key,items in zip(('allocation-samples','allocation-sites','allocation-trends'),
                             (samples,sites,results)):
            tables.setdefault(key,[]).extend(dict(run=r['run'],**row) for row in items)
        waits=[m for m in tables.get('idle',[]) if m['run']==r['run']]
        r.update(memory_samples=len(samples))
        if (r['status']=='ok' and (len(samples)!=len(STEPS) or len(waits)!=1 or
                (waits[0].get('seconds') or 0)<1500 or r['questions']!=6)):
            r['status']='memory_review'
    return tables
