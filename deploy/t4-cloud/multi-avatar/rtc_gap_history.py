"""Replay receiver decisions, never the outcome of an imagined network change."""
import argparse
from collections import Counter, deque
import gzip
import json
from pathlib import Path
import subprocess

from rtc_gap_audit import expect
from rtc_lab_audit import count, require, write_csv
from rtc_review import collect, read, LABELS

STAGES=('41','42','43','43-special','44','44-pause','45','46','47','48','49','410','411','425')
FIELDS=('route_id','window_ms','framesDecoded','freezeCount','audio_lost','video_lost',
        'rtt_ms','receive_gap_ms','present_gap_ms','audio_buffer_ms','video_buffer_ms')
REASONS=('incomplete','unchecked','not_udp','missing_route','mixed','direct','relay_udp')
LIMIT=6


def section(stage):
    return 'design' if stage in ('49','411') else 'other'


def route(row,checked,windows):
    if checked['status']!='ok':
        return 'incomplete'
    if checked['reason'] or checked['route_ok']!=1 or not checked['model_seen']:
        return 'unchecked'
    if row['protocol']!='udp' or row['relay'] not in ('','udp'):
        return 'not_udp'
    if not windows or any(w.get('route_id') is None for w in windows):
        return 'missing_route'
    if row['ice']=='relay' and row['relay']=='udp':
        name,code='relay_udp',2
    elif row['ice'] in ('prflx','host','srflx') and not row['relay']:
        name,code='direct',1
    else:
        return 'mixed'
    return name if all(type(w['route_id']) is int and w['route_id']==code for w in windows) else 'mixed'


def source(root,stage,seen):
    require(stage in LABELS,'batch')
    checks=collect(root,stage,seen)['runs']
    records=read(root,'runs')
    windows={r['run']:[] for r in records}
    require(len(windows)==len(records),'repeated recording')
    with gzip.open(root/'media.jsonl.gz','rt',encoding='utf8')as stream:
        for line in stream:
            w=json.loads(line)
            require(w['run'] in windows,'unexpected run')
            if not w.get('tx_final'):
                windows[w['run']].append(w)
    for row,check in zip(records,checks,strict=True):
        require(row['slot']==check['slot'],'run order')
        series=windows[row['run']]
        label=route(row,check,series)
        yield dict(batch=stage,scope=section(stage),slot=check['slot'],mode=check['mode'],
                   config=check['config'],classification=label),row,series


def verify(row,series):
    require(len(series)==int(row['windows']) and row['playout']=='60','input scope')
    for i,w in enumerate(series,1):
        require(count(w['window']) and w['window']==i and count(w['time_ms']) and
                count(w['freezeCount']) and count(w['freeze_ms']),'window')
        require(type(w['route_id']) is int and w['route_id'] in (1,2) and
                w.get('playout_target_ms') in (60,90,120),'metadata')
    require(sum(w['freezeCount'] for w in series)==int(row['freezes']) and
            sum(w['freeze_ms'] for w in series)==int(row['freeze_ms'])==int(row['window_freeze_ms']),
            'main and monitor differ')


def decisions(observations):
    policy={arm:(60,0,0) for arm in 'AB'}
    previous=None
    history=deque(maxlen=LIMIT)
    segment=0
    # Missing counters invalidate a decision. Never infer silence or smoothness.
    for w in observations:
        record={k:w.get(k) for k in ('window','freezeCount','freeze_ms','playout_target_ms',
               'receive_gap_ms','present_gap_ms','audio_buffer_ms','video_buffer_ms','audio_lost','video_lost')}
        valid=all(count(w.get(k)) for k in FIELDS) and 500<=w['window_ms']<=1800
        linked=previous is not None and previous['window']+1==w['window'] and (
               500<=w['time_ms']-previous['time_ms']<=1800)
        if not linked or not valid:
            policy={arm:(60,0,0) for arm in 'AB'}
            history.clear()
        start=bool(valid and not linked)
        if start:
            segment+=1
        record.update(valid=int(valid),start=int(start),segment=segment if valid else None,
                      continuous=len(history),lead=None,signal=None,applied=None,prior_diff=None,
                      after_diff=None,before_A=None,before_B=None,after_A=None,after_B=None,
                      expected=None)
        if valid:
            for arm in policy:
                before,high,quiet=policy[arm]
                target,h,q,eligible,applied=expect(w,before,high,quiet,arm,w['route_id'])
                policy[arm]=(target,h,q)
                record['before_'+arm]=before
                record['after_'+arm]=target
                if arm=='B':
                    record.update(signal=int(eligible),applied=int(applied))
            lead=next((n for n,x in enumerate(reversed(history),1) if x),None)
            record.update(lead=lead,prior_diff=int(record['before_A']!=record['before_B']),
                          after_diff=int(record['after_A']!=record['after_B']),
                          expected=[record['after_A'],record['after_B'],60,60])
            # Count a strictly earlier signal first, even if this window qualifies too.
            if lead:
                bucket='earlier'
            elif len(history)<min(LIMIT,w['window']-1):
                bucket='unknown'
            elif record['signal']:
                bucket='current'
            else:
                bucket='none'
            history.append(record['signal'])
        else:
            bucket='unknown'
        record['timing']=bucket
        previous=w if valid else None
        yield record

def verify_js(segments,expected):
    payload=dict(fields=FIELDS,segments=segments)
    child=subprocess.run(['node',str(Path(__file__).with_suffix('.cjs'))],
                         input=json.dumps(payload,separators=(',',':')).encode(),capture_output=True,timeout=60)
    require(not child.returncode and not child.stderr and json.loads(child.stdout)==expected,
            'JavaScript and independent replay disagree')


def totals(rows):
    def score(a):
        return sum(r['freezeCount'] for r in a),sum(r['freeze_ms'] for r in a)
    counts,milliseconds=score(rows)
    ok=[r for r in rows if r['valid']]
    result=dict(runs=len({(r['batch'],r['slot']) for r in rows}),windows=len(rows),valid=len(ok),
                segments=sum(r['start'] for r in rows),signals=sum(r['signal'] for r in ok),
                signal_sessions=len({(r['batch'],r['slot'])for r in ok if r['signal']}),
                signal_freeze_windows=sum(r['signal'] for r in ok if r['freezeCount']),
                signal_before_any_freeze=sum(r['signal'] for r in ok if not r['seen']),
                raised=sum(r['applied'] for r in ok),diff_windows=sum(r['after_diff'] for r in ok),
                freeze_windows=sum(bool(r['freezeCount'])for r in rows),freezes=counts,frozen_ms=milliseconds)
    for key in ('earlier','current','none','unknown'):
        result[key],result[key+'_ms']=score([r for r in rows if r['timing']==key])
    result['prior_diff'],result['prior_diff_ms']=score([r for r in ok if r['prior_diff']])
    result['same_signal'],result['same_signal_ms']=score([r for r in ok if r['signal']])
    return result


def analyze(docs,dest,stages=STAGES):
    require(stages and len(set(stages))==len(stages) and set(stages)<=set(STAGES),'stage order')
    records,rows,segments,expected=[],[],[],[]
    seen=set()
    for key in stages:
        for meta,run,series in source(docs/('rtc-b'+key),key,seen):
            records.append(dict(meta))
            if meta['classification'] not in ('direct','relay_udp'):
                continue
            verify(run,series)
            observed=[]
            seen_count=0
            for event,w in zip(decisions(series),series,strict=True):
                prediction=event.pop('expected')
                if event['start']:
                    segments.append([])
                    expected.append([])
                if event['valid']:
                    segments[-1].append([w[k]for k in FIELDS])
                    expected[-1].append(prediction)
                seen_count+=w['freezeCount']
                observed.append(dict(meta,**event,seen=seen_count))
            records[-1].update(totals(observed))
            rows.extend(observed)
    require(rows and segments,'no valid samples')
    verify_js(segments,expected)
    output=[]
    for name,subset in [('all',rows)]+[
            (k,[r for r in rows if r[attr]==k])for attr,keys in (
                ('scope',('design','other')),('classification',('direct','relay_udp')),('batch',stages)) for k in keys]:
        if subset:
            output.append(dict(group=name,**totals(subset)))
    audit=[]
    for name in ('all',*stages):
        counts=Counter(t['classification']for t in records if name=='all'or t['batch']==name)
        require(set(counts)<=set(REASONS),'classification')
        audit.append(dict(batch=name,attempts=sum(counts.values()),**{k:counts[k]for k in REASONS}))
    events=[r for r in rows if r['freezeCount'] or r['signal'] or r['prior_diff'] or r['after_diff']
            or not r['valid'] or (r['start'] and r['window']!=1)]
    dest.mkdir(exist_ok=False)
    for title,table in [('scope',audit),('statistics',output),('runs',records),('events',events)]:
        if table:
            write_csv(dest/(title+'.csv'),table)
    return audit,output,records,events


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('docs',type=Path)
    cli.add_argument('dest',type=Path)
    args=cli.parse_args()
    print(analyze(args.docs,args.dest)[1][0])
