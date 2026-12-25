"""Relative media progress from the archived, paired N loopback frames only."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from statistics import fmean, median
import tempfile

from rtc_gap_audit import audit as validate
from rtc_lab_audit import require, count, write_csv
from rtc_lab_series import restore
from rtc_loop_review import equal_reports, rows, by_slot, number, capture

ARCHIVE_SHA='fdbb407fa8178078a66e6c701a04c8b565b5c32daf9b1f1e9ec2c8710dfe4e80'
WINDOWS=(3,18,24,30,36,42,48)
VALUES=('grid','receive','wait','video','audio','lead')
CAUSES=('missing_receive','missing_clock','both_missing')


def series(record):
    """Frame membership uses one browser time base. Never subtract sender time."""
    video=record['joined']
    frames=record['frames']
    arrivals=record['arrivals']
    require(len(frames)==len(video)>0 and arrivals,'telemetry')
    require(all(len(e)==2 and count(e[0]) and count(e[1]) for e in arrivals) and
            arrivals[0][0]==0 and all(x[0]<y[0] for x,y in zip(arrivals,arrivals[1:])),'source')
    previous=-1
    unit=-1
    time=-1
    result=[]
    for image,rel in zip(frames,video,strict=True):
        index,present,display,received,_,_=image
        require(count(index) and index>previous and rel['frame']==index and
                count(present) and rel['presentation_ms']==present and
                number(display)>=time and abs(rel['display_target_ms']-display)<=1,'frame')
        n=rel['video_unit']
        require(count(n) and unit<n<len(arrivals),'video unit')
        previous,unit,time=index,n,display
        row=dict(time=display)
        reason=rel['reason']
        if reason:
            require(reason in ('no_video_source','uncertain_display','unmatched','no_bracket','wide_bracket')
                    and rel['clock_difference_ms'] is None,'missing clock')
        lag=None if received is None else number(received)
        if lag is None or reason:
            row['cause']=('both_missing' if lag is None and reason else
                          'missing_clock' if reason else 'missing_receive')
        else:
            left,right=rel['audio_before'],rel['audio_after']
            require(count(left) and count(right) and 0<right-left<=4 and
                    0<number(rel['audio_span_ms'])<=80 and lag>=0,'clock pair')
            lead=number(rel['clock_difference_ms'])
            require((left-n)*20-.01<=lead<=(right-n)*20+.01,'audio alignment')
            tick=n*20
            row.update(grid=arrivals[n][0]/1000-tick,receive=lag-tick,
                       wait=time-lag,video=time-tick,audio=time-tick-lead,lead=lead)
        result.append(row)
    return result


def verify(r):
    require(abs(r['video']-r['wait']-r['receive'])<.002 and
            abs(r['video']-r['audio']-r['lead'])<.002,'media progress')


def periods(points,at,*,last_only=False):
    require(len(at)==49 and all(count(v)for v in at) and
            all(500<=b-a<=1500 for a,b in zip(at,at[1:])),'sample order')
    output=[]
    ref=None
    for stop in WINDOWS:
        block=[r for r in points if at[stop-2]<r['time']<=at[stop]]
        callbacks=len(block)
        by_time={r['time']:r for r in block}
        if last_only:
            block=list(by_time.values())
        good=[r for r in block if 'cause' not in r]
        missing=Counter(r['cause']for r in block if 'cause'in r)
        require(set(missing)<=set(CAUSES),'missing reason')
        kept=len(good)
        row=dict(end=stop,callbacks=len(block),paired=kept,coincident=callbacks-len(by_time),
                 **{k:missing[k]for k in CAUSES})
        if kept<75 or kept*10<len(block)*9:
            row['status']='sparse'
        else:
            values={k:fmean(t[k]for t in good)for k in VALUES}
            verify(values)
            if stop==WINDOWS[0]:
                ref=values
            if ref is None:
                row['status']='no_reference'
            else:
                row['status']='ok'
                row.update({k:round(values[k]-ref[k],3)for k in VALUES})
                verify(row)
        output.append(row)
    return output


def grouped(readings):
    summary=[]
    for name in ('clean','once','cluster','spaced','repeated'):
        for arm in 'AB':
            for stop in WINDOWS:
                modes={'cluster','spaced'}if name=='repeated'else {name}
                group=[r for r in readings if r['mode']in modes and r['arm']==arm and r['end']==stop]
                require(len(group)==(8 if name=='repeated' else 4) and
                        len(group)==len({r['slot']for r in group}),'balanced')
                ok=sum(r['status']=='ok' for r in group)
                row=dict(mode=name,arm=arm,end=stop,sessions=len(group),measured=ok,
                         callbacks=sum(r['callbacks'] for r in group),
                         paired=sum(r['paired'] for r in group))
                if ok==len(group):
                    row.update({k:round(median(r[k] for r in group),3)for k in VALUES})
                summary.append(row)
    return summary


def progress(docs,archive,dest):
    require(not dest.exists(),'new output directory required')
    require(archive.stat().st_size==5560397 and sha256(archive.read_bytes()).hexdigest()==ARCHIVE_SHA,
            'unknown measurements')
    with tempfile.TemporaryDirectory()as folder:
        tmp=Path(folder)
        data=restore(archive,tmp/'records','N')
        check=tmp/'checked'
        sessions,groups=validate(docs/'avatar-engine-rtc-b452-locked.csv',data,check,direct=True,settle=True)
        equal_reports(docs/'rtc-b452-loopback',check)
        return checked_periods(sessions,groups,data,check,dest)


def checked_periods(sessions,groups,data,check,dest):
    """Accept only the verified N inputs from the independent or bundled replay."""
    timeline=[]
    sensitivity=[]
    require(len(sessions)==32 and len(groups)==8 and all(r['state']=='paired'for r in groups),
            'incomplete series')
    display=by_slot(rows(check,'presentation'))
    sources={f.stem:f for job in data for f in job.glob('N[0-9][0-9].json')}
    for s in sessions:
        slot=s['slot']
        src=sources[slot].read_bytes()
        require(sha256(src).hexdigest()==s['digest'],'original digest')
        raw=json.loads(src)['data']
        capture(raw,s,display[slot])
        points=series(raw)
        at=[r['at'] for r in raw['samples']]
        report=periods(points,at)
        info={k:s[k]for k in ('slot','group','mode','arm','dropped','player')}
        timeline.extend(dict(**info,**r) for r in report)
        sensitivity.extend(dict(**info,**r) for r in periods(points,at,last_only=True))
    summary=grouped(timeline)
    reduced=grouped(sensitivity)
    dest.mkdir()
    write_csv(dest/'periods.csv',timeline)
    write_csv(dest/'changes.csv',summary)
    write_csv(dest/'last_per_time.csv',sensitivity)
    write_csv(dest/'last_changes.csv',reduced)
    return timeline,summary


if __name__=='__main__':
    from argparse import ArgumentParser
    cli=ArgumentParser(description=__doc__)
    cli.add_argument('docs',type=Path)
    cli.add_argument('archive',type=Path)
    cli.add_argument('dest',type=Path)
    params=cli.parse_args()
    periods_,changes=progress(params.docs,params.archive,params.dest)
    print(len(periods_),'periods',sum(e['status']=='ok' for e in periods_),'measured')
