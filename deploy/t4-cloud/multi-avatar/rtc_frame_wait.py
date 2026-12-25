"""Decompose two timestamps of the same submitted frames, without joining wall clocks."""
import argparse
from collections import Counter,deque
import csv
import gzip
import json
from pathlib import Path
from statistics import median

from rtc_cadence import Cadence,count,delta
from rtc_gap_history import LIMIT,STAGES,source,verify
from rtc_lab_audit import require,write_csv

SCOPE=('direct','relay_udp')
KEYS="""callbacks resets intervals single multi long single_long multi_long unknown_rx reversed_rx
        negative_wait single_long_unknown single_long_lt140 single_long_140_219 single_long_ge220
        single_ge220 covered_ge220 single_long_display single_long_display_unknown
        prior_unknown prior_clean prior_signal prior_receive prior_present recurrent first_or_isolated
        prior_wait_valid prior_wait_unknown""".split()


def load(path):
    with path.open('r',encoding='utf-8-sig',newline='')as stream:
        return list(csv.DictReader(stream))


def wait(frame):
    return delta(frame['presentation_ms'],frame.get('received_ms'))


def sample(before,frame):
    step=frame['frame']-before['frame']
    if step<=0:
        return None
    p=frame['presentation_ms']-before['presentation_ms']
    rx=delta(frame.get('received_ms'),before.get('received_ms'))
    display=delta(frame.get('display_ms'),before.get('display_ms'))
    for key,expected in [('skipped',step-1),('present_gap_ms',p),('receive_gap_ms',rx)]:
        actual=frame.get(key,expected)
        require(type(actual) is type(expected) and actual==expected,'recorded interval disagrees')
    require(p>=0,'time reversal')
    a,b=wait(before),wait(frame)
    if rx is not None:
        require(b-a==p-rx,'frame arithmetic')
    return step,p,rx,display,a,b


class Stream:
    def __init__(self):
        self.hist=Cadence()
        self.events=[]
        self.tally=Counter()
        self.before=None
        self.history=deque(maxlen=LIMIT)
        self.last_long=None
        self.segment=1

    def add(self,frame):
        # Recompute the existing counters *and* independently classify every pair.
        self.hist.add(frame)
        count(frame.get('decode_ms'),optional=True)
        before,self.before=self.before,frame
        c=self.tally
        c['callbacks']+=1
        if before is None:
            return
        value=sample(before,frame)
        if value is None:
            c['resets']+=1
            self.segment+=1
            self.history.clear()
            self.last_long=None
            return
        step,p,rx,display,a,b=value
        single=step==1
        long=p>120
        valid=rx is not None and rx>=0
        large=valid and rx>=220
        ready=valid and a>=0 and b>=0
        c['intervals']+=1
        c['single' if single else 'multi']+=1
        c['unknown_rx']+=rx is None
        c['reversed_rx']+=rx is not None and rx<0
        c['negative_wait']+=(a is not None and a<0) or (b is not None and b<0)
        if long:
            c['long']+=1
            c['single_long' if single else 'multi_long']+=1
        if single and large:
            c['single_ge220']+=1
            c['covered_ge220']+=not long
        prior_rx=prior_present=within=None
        prior=''
        if single and long:
            mark='unknown' if not valid else 'lt140' if rx<140 else '140_219' if rx<220 else 'ge220'
            c['single_long_'+mark]+=1
            if display is None or display<0:
                c['single_long_display_unknown']+=1
            else:
                c['single_long_display']+=display>120
            c['prior_wait_valid' if ready else 'prior_wait_unknown']+=1
            if len(self.history)==LIMIT:
                prior_rx=max(r for r,_ in self.history)
                prior_present=max(t for _,t in self.history)
                c['prior_receive']+=prior_rx>=140
                c['prior_present']+=prior_present>120
                prior='signal' if prior_rx>=140 or prior_present>120 else 'clean'
            else:
                prior='unknown'
            c['prior_'+prior]+=1
            within=None if self.last_long is None else frame['presentation_ms']-self.last_long
            c['recurrent' if within is not None and within<=1000 else 'first_or_isolated']+=1
            self.last_long=frame['presentation_ms']
        if long or single and large:
            self.events.append(dict(segment=self.segment,callback=c['callbacks'],frame=frame['frame'],
                step=step,at=frame['presentation_ms'],present=p,receive=rx,display=display,
                decode=frame.get('decode_ms'),before=a,after=b,
                consumed=a-b if ready else None,prior=prior,prior_count=len(self.history),
                prior_max_rx=prior_rx,prior_max_present=prior_present,since_long=within))
        if single and valid:
            self.history.append((rx,p))
        else:
            self.history.clear()

    def reconcile(self,record,reference):
        c=self.tally
        standard=self.hist.summary()
        require(record['overflow']=='0' and c['callbacks']==int(record['frames'])>0,'trace coverage')
        if reference is not None:
            require(all(reference[k]==('' if v is None else str(v))for k,v in standard.items()),'cadence')
        require(all(standard[k]==c[k]for k in ('callbacks','resets','intervals','multi')) and
                standard['present_over120']==c['long'] and
                c['single']+c['multi']==c['intervals']==c['callbacks']-1-c['resets'] and
                c['single_long']+c['multi_long']==c['long'] and
                sum(c['single_long_'+k]for k in ('unknown','lt140','140_219','ge220'))==
                c['single_long']==c['prior_unknown']+c['prior_clean']+c['prior_signal']==
                c['first_or_isolated']+c['recurrent']==c['prior_wait_valid']+c['prior_wait_unknown'] and
                c['covered_ge220']+c['single_long_ge220']==c['single_ge220'] and
                len(self.events)==c['long']+c['covered_ge220'],'pair totals')
        return dict(cadence=int(reference is not None),freezes=int(record['freezes']),
                    frozen_ms=int(record['freeze_ms']),**{k:c[k]for k in KEYS})


def medians(items):
    def mid(name):
        values=[e[name]for e in items if e[name] is not None]
        return median(values)if values else None
    return {name+'_median':mid(name)for name in ('present','receive','display','decode','before','after','consumed')}


def analyze(docs,dest,stages=STAGES):
    require(stages and len(set(stages))==len(stages) and set(stages)<=set(STAGES),'batches')
    origin=load(docs/'rtc-b450-history'/'runs.csv')
    original={(m['batch'],m['slot']):m for m in origin if m['batch']in stages}
    require(len(original)==sum(m['batch']in stages for m in origin),'duplicate scope')
    seen=set()
    events,runs=[],[]
    for key in stages:
        root=docs/('rtc-b'+key)
        index={}
        for meta,row,series in source(root,key,seen):
            locked=original.pop((key,meta['slot']))
            require(all(str(x)==locked[k]for k,x in meta.items()),'scope change')
            state=None
            if meta['classification'] in SCOPE:
                verify(row,series)
                require(locked['freezes']==row['freezes'] and locked['frozen_ms']==row['freeze_ms'],'summary')
                state=Stream()
            index[row['run']]=(meta,row,state)
        cadence=root/'cadence.csv'
        prior={}
        if cadence.exists():
            table=load(cadence)
            prior={r['slot']:r for r in table}
            require(len(prior)==len(table)==len(index) and set(prior)=={m['slot']for m,_,_ in index.values()},
                    'cadence scope')
        counts=Counter()
        with gzip.open(root/'frames.jsonl.gz','rt',encoding='utf8')as stream:
            for line in stream:
                f=json.loads(line)
                ident=f['run']
                require(ident in index,'foreign frame')
                counts[ident]+=1
                obj=index[ident][2]
                if obj is not None:
                    obj.add(f)
        for ident,(m,r,s) in index.items():
            require(counts[ident]==int(r['frames'] or 0),'length')
            if s is None:
                continue
            runs.append(dict(m,**s.reconcile(r,prior.get(m['slot']))))
            events.extend(dict(m,**e)for e in s.events)
    require(not original and runs,'coverage')
    totals=[]
    groups=[]
    for key,labels in (('all',['all']),('scope',['design','other']),('classification',SCOPE),('batch',stages)):
        for label in labels:
            subset=[v for v in runs if key=='all'or v[key]==label]
            if not subset:
                continue
            values={k:sum(v[k]for v in subset)for k in ('freezes','frozen_ms','cadence',*KEYS)}
            totals.append(dict(group=label,runs=len(subset),single_long_runs=sum(v['single_long']>0 for v in subset),
                               **values))
            points=[e for e in events if (key=='all'or e[key]==label)and e['step']==1 and e['consumed']is not None]
            for name,selected in (
                ('long',[e for e in points if e['present']>120]),
                ('ge220_long',[e for e in points if e['receive']>=220 and e['present']>120]),
                ('ge220_short',[e for e in points if e['receive']>=220 and e['present']<=120]),
                ('lt140_long',[e for e in points if e['receive']<140 and e['present']>120])):
                groups.append(dict(group=label,condition=name,events=len(selected),
                    runs=len({(e['batch'],e['slot'])for e in selected}),**medians(selected)))
    dest.mkdir()
    for table,content in [('runs',runs),('statistics',totals),('events',events),('waiting',groups)]:
        write_csv(dest/(table+'.csv'),content)
    return runs,totals,events,groups


if __name__=='__main__':
    cmd=argparse.ArgumentParser(description=__doc__)
    cmd.add_argument('docs',type=Path)
    cmd.add_argument('dest',type=Path)
    args=cmd.parse_args()
    runs,totals,events,groups=analyze(args.docs,args.dest)
    print(len(runs),'sessions',totals[0]['callbacks'],'callbacks',len(events),'events')
