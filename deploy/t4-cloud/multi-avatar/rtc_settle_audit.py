"""Quantify observed queue recovery separately from the browser hint."""
import csv
from collections import defaultdict
import math
from statistics import median

from rtc_gap_pattern import HOLD,PROFILES
from rtc_lab_audit import require,write_csv


def number(value):
    require(type(value) in (int,float,str) and math.isfinite(float(value)),'invalid measurement')
    value=float(value)
    return int(value)if value.is_integer()else value

LENGTH=48
STEADY=3
TRACKS=('audio','video')
TIMES=(18,30,48)


def start_window(condition):
    schedule=PROFILES[condition]
    return 1 if not schedule else (schedule[-1]+HOLD+999)//1000+1


def observe(r,interval):
    require(r['slot']==interval['slot']and r['second']==interval['second']and
            number(r['ms'])==number(interval['elapsed_ms']),'window link')
    means=[number(r[k+'_mean']) if r[k+'_mean'] not in ('',None) else None for k in TRACKS]
    require(all(v is None or v>=0 for v in means),'negative delay')
    audio=number(interval['concealed'])
    require(audio>=0 and int(audio)==audio,'invalid count')
    total=0
    for k in ('freezeCount','audio_lost','video_lost','framesDecoded'):
        x=number(r[k])
        require(x==int(x) and x>=0,'invalid increment')
        if k!='framesDecoded':
            total+=x
    verified=all(m is not None for m in means)
    hinted=number(r['before'])==number(r['after'])==60
    media=number(r['framesDecoded'])>0 and total==audio==0
    healthy=hinted and verified and media and max(means)<=100
    return dict(slot=r['slot'],second=number(r['second']),ms=number(r['ms']),
                audio=means[0],video=means[1],verified=int(verified),hinted=int(hinted),
                media=int(media),healthy=int(healthy),concealed=audio)


def recovery(meta,windows,intervals):
    require(len(windows)==LENGTH and len(intervals)==LENGTH+1,'coverage')
    require(intervals[0]['slot']==meta['slot'] and number(intervals[0]['second'])==0,'initial')
    start=start_window(meta['mode'])
    series=[]
    previous=high=streak=0
    confirmed=None
    relapsed=False
    for n,(w,i) in enumerate(zip(windows,intervals[1:],strict=True),1):
        point=observe(w,i)
        require(point['slot']==meta['slot'] and point['second']==n and
                500<=point['ms']-previous<=1500 and number(w['before'])==(high or 60),'order')
        previous=point['ms']
        high=number(w['after'])
        require(high in (60,90,120),'unexpected hint')
        eligible=n>=start
        if eligible and point['healthy']:
            streak+=1
        else:
            if confirmed is not None:
                relapsed=True
            streak=0
        if confirmed is None and streak==STEADY:
            confirmed=previous
        point.update(eligible=int(eligible),streak=streak)
        series.append(point)
    last=max((n for n,w in enumerate(windows,1) if number(w['after'])!=60),default=0)
    anchor=None if last==LENGTH else 0 if not last else series[last]['ms']
    later=series[start-1:]
    tail=series[18:]
    details=dict(first_window=start,returned_ms=anchor,verified_ms=confirmed,
                 right_censored=int(confirmed is None),relapsed=int(relapsed),end_ok=int(streak>=STEADY),
                 final_ms=previous,missing=sum(not e['verified']for e in later),
                 final30_freezes=sum(number(w['freezeCount'])for w in windows[18:]),
                 final30_frozen_ms=sum(number(w['freeze_ms'])for w in windows[18:]),
                 final30_concealed=sum(e['concealed']for e in tail))
    for track in TRACKS:
        for second in TIMES:
            details[f'{track}_{second}']=series[second-1][track]
        details[track+'_over150']=sum(e[track] is not None and e[track]>150 for e in later)
        details[track+'_over150_after_return']=sum(e[track] is not None and e[track]>150 and
            anchor is not None and e['ms']>anchor for e in later)
    return details,series


def table(root,name):
    with (root/(name+'.csv')).open(encoding='utf8',newline='')as fp:
        return list(csv.DictReader(fp))


def aggregate(complete):
    result=[]
    for name,test in [('all',lambda r:True),('forward',lambda r:int(r['group'])<=4),
                      ('reverse',lambda r:int(r['group'])>4)]:
        for profile in PROFILES:
            for arm in 'AB':
                chosen=[r for r in complete if test(r)and r['mode']==profile and r['arm']==arm]
                if not chosen:
                    continue
                def mid(k):
                    values=[r[k]for r in chosen if r[k] is not None]
                    return median(values)if len(values)==len(chosen)else None
                row=dict(order=name,mode=profile,arm=arm,count=len(chosen),
                         returned_ms=mid('returned_ms'),verified_ms=mid('verified_ms'))
                for k in ['right_censored','relapsed','missing','end_ok','final30_freezes',
                          'final30_frozen_ms','final30_concealed']:
                    row[k]=sum(r[k]for r in chosen)
                for track in TRACKS:
                    for moment in TIMES:
                        k=f'{track}_{moment}'
                        row[k]=mid(k)
                    for suffix in ('_over150','_over150_after_return'):
                        row[track+suffix]=sum(r[track+suffix]for r in chosen)
                result.append(row)
    return result


def postcheck(root):
    from rtc_gap_audit import settle_schedule
    plans=settle_schedule()
    runs=table(root,'runs')
    require(len(runs)==len(plans) and all(
        all(r[k]==v for k,v in p.items())for r,p in zip(runs,plans,strict=True)),'wrong series')
    groups=table(root,'pairs')
    require(len(groups)*4==len(runs),'groups')
    owners={r['slot']for r in runs if r['state']in ('measured','partial')}
    def grouped(name):
        items=defaultdict(list)
        if owners:
            for w in table(root,name):
                require(w['slot']in owners,'foreign window')
                items[w['slot']].append(w)
        return items
    hints=grouped('hints')
    samples=grouped('intervals')
    results,points=[],[]
    for n,g in enumerate(groups):
        block=runs[n*4:n*4+4]
        paired=g['state']=='paired'
        require(int(g['group'])==n+1 and g['first']==block[0]['slot']and g['last']==block[-1]['slot'] and
                (not paired or all(e['state']=='measured' for e in block)),'incomplete group')
        for r in block:
            meta={k:r[k]for k in ('slot','group','mode','arm','state')}
            meta['paired']=int(paired)
            if r['slot']in owners:
                detail,timeline=recovery(meta,hints[r['slot']],samples[r['slot']])
                meta.update(detail)
                points.extend(timeline)
            results.append(meta)
    summary=aggregate([r for r in results if r['paired']])
    for label,values in [('recovery',results),('stable',points),('recovery_summary',summary)]:
        if values:
            write_csv(root/(label+'.csv'),values)
    return results,summary
