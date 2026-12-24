"""Descriptive counts for every attempted pause, normal and interruption trial.

Paired conclusions are the separate job of compare_rtc_trials.py. Never infer
a number of successful answers from a partial provider response.
"""
from collections import Counter,defaultdict
import csv
import math
from statistics import median


def describe(values):
    values=sorted(x for x in values if x is not None)
    if any(not math.isfinite(x) or x<0 for x in values):
        raise ValueError('Invalid timing')
    return dict(n=len(values),median=median(values) if values else None,
                p95=values[math.ceil(.95*len(values))-1] if values else None,
                peak=values[-1] if values else None)


def validate_deadlines(row):
    """Older archives do not split deadlines into pending and timed out."""
    for total, parts in (
        ('endpoint_expired',('endpoint_unfinished','endpoint_timed_out')),
        ('endpoint_grace_entries',('endpoint_grace_resumes','endpoint_grace_normal',
                                  'endpoint_grace_holds','endpoint_grace_other','endpoint_grace_pending')),
    ):
        if not any(k in row for k in parts) and not (
                total=='endpoint_grace_entries' and total in row):
            continue
        if (any(type(row.get(k)) is not int or row[k]<0 for k in (total,*parts))
                or sum(row[k] for k in parts)!=row[total]):
            raise ValueError('Inconsistent pause diagnostics')
    if 'endpoint_grace_entries' in row:
        peak=row.get('endpoint_grace_peak_ms')
        if (type(peak) is not int or peak not in (0,20,40,60)
                or bool(peak)!=bool(row['endpoint_grace_entries']) or row['endpoint_grace_pending']>1):
            raise ValueError('Invalid grace duration')


def summarize(tables,plans):
    runs=tables['runs']
    if (len(plans)!=len(runs) or len({r['slot'] for r in runs})!=len(runs)
            or len({r['run'] for r in runs})!=len(runs)):
        raise ValueError('Distinct plans and matching runs are required')
    checks={r['run']:r for r in tables['checks']}
    if len(checks)!=len(runs) or len(tables['checks'])!=len(runs):
        raise ValueError('Need one check per attempt')
    groups=defaultdict(list)
    indexes={}
    for name in ('turns','voice','media','lifecycle'):
        index=defaultdict(list)
        for record in tables.get(name,[]):
            if record['run'] not in checks:
                raise ValueError('Unidentified evidence')
            index[record['run']].append(record)
        indexes[name]=index
    for r,p in zip(runs,plans):
        check=checks.get(r['run'])
        if (not check or check['slot']!=p['slot']
                or any(r[k]!=p[k] for k in ('slot','mode','config','block','arm'))):
            raise ValueError('Plan mismatch')
        if not check.get('reason') and (
                r['status']!='ok' or not check['complete_summary'] or check['exit_code']!=0
                or len(indexes['turns'][r['run']])!=r['questions']
                or r['questions']<int(p['questions'])):
            raise ValueError('Incomplete trial missing a reason')
        groups[p['phase'],r['mode'],r['config']].append(r)
    extended=any('endpoint_unfinished' in row for row in tables.get('voice',()))
    for row in tables.get('voice',()):
        validate_deadlines(row)
    result=[]
    for (phase,mode,config),members in groups.items():
        passed=[r for r in members if not checks[r['run']].get('reason')]
        reasons=Counter(checks[r['run']]['reason'] for r in members if r not in passed)
        def join(name,rows):
            return [v for r in rows for v in indexes[name][r['run']]]
        turns=join('turns',passed)
        voice=join('voice',members)
        lifecycle=join('lifecycle',members)
        media=join('media',members)
        item=dict(phase=phase,mode=mode,config=config,slots=' '.join(r['slot'] for r in members),
                  attempted=len(members),passed=len(passed),recorded_turns=len(turns),
                  reasons=' '.join('%s=%d'%(k,v) for k,v in sorted(reasons.items())),
                  missing_summary=sum(not checks[r['run']]['complete_summary'] for r in members),
                  lifecycle_runs=len(lifecycle),server_rows=len(voice),media_windows=len(media),
                  missing_media_runs=sum(not indexes['media'][r['run']] for r in members))
        for key in ('firstMs','asrMs','modelMs','renderMs','browserMs'):
            for field,value in describe(t.get(key) for t in turns).items():
                item[key+'_'+field]=value
        for rows,names in ((media,('video_lost','audio_lost','freezeCount','freeze_ms')),
                           (voice,('endpoint_holds','endpoint_resumes','endpoint_expired',
                                   'endpoint_late_resumes','endpoint_cancelled')),
                           (lifecycle,('pause_probe_normal','pause_probe_hold','pause_probe_fallback',
                                       'pause_probe_timeout','pause_probe_unknown','pause_probe_empty'))):
            for name in names:
                counts=[r[name] for r in rows if r.get(name) is not None]
                item[name]=sum(counts) if counts else None
                item[name+'_observations']=len(counts)
        if extended:
            for name in ('endpoint_unfinished','endpoint_timed_out','endpoint_failed',
                         'endpoint_grace_entries','endpoint_grace_resumes','endpoint_grace_normal',
                         'endpoint_grace_holds','endpoint_grace_other','endpoint_grace_pending'):
                counts=[r[name] for r in voice if r.get(name) is not None]
                item[name]=sum(counts) if counts else None
                item[name+'_observations']=len(counts)
        result.append(item)
    return result


def export(tables,plans,target):
    rows=summarize(tables,plans)
    if not rows:
        raise ValueError('No trials')
    with target.open('x',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    return rows
