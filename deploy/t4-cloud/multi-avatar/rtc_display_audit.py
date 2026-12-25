"""Join the browser's frame callback, playback counters and refresh timeline.

Counts are source steps, submissions and callbacks, never panel scans.
Only anonymous deltas enter the traces. No media, RTP origin or page content.
"""
import bisect
import csv
import gzip
import hashlib
import json
import math


def _number(x):
    return type(x) is int and 0 <= x <= 2**53-1


def _p(values, percent):
    return sorted(values)[math.ceil(len(values)*percent/100)-1]


def measure(trace, frames=None):
    """Match by submission index and rounded local time, never by row number."""
    if (trace['version'] != 1 or trace['attached'] is not True or
            any(not _number(trace[k]) or trace[k] for k in ('errors','hidden','overflow'))):
        raise ValueError('Incomplete display trace')
    rows, refresh = trace['frames'], trace['refresh']
    if not (2 <= len(rows) <= 16000 and 2 <= len(refresh) <= 64000):
        raise ValueError('Unexpected display sample count')
    if any(len(r)!=9 or not all(_number(x) for x in r[:8]) or r[6]>r[5] or
           (r[8] is not None and not (_number(r[8]) and r[8]<2**32))
           for r in rows) or rows[0][8] is not None:
        raise ValueError('Malformed playback counters')
    if any(len(r)!=2 or not all(_number(x) for x in r) for r in refresh):
        raise ValueError('Missing refresh time')
    if any(b[0] <= a[0] or b[1] < a[1] for a,b in zip(refresh,refresh[1:])):
        raise ValueError('Non-monotone refresh clock')
    raf=[r[1] for r in refresh]
    if raf[0]>rows[0][4]+100000 or raf[-1]<rows[-1][4]-100000:
        raise ValueError('Incomplete refresh timeline')
    matched=0
    if frames is not None:
        index={f['frame']:f['presentation_ms'] for f in frames}
        if len(index)!=len(frames):
            raise ValueError('Duplicate submission number')
        for n,pt,*_ in rows:
            if n in index:
                if abs(index[n]*1000-pt)>501:
                    raise ValueError('Unrelated presentation clocks')
                matched+=1
        if matched<.98*max(len(index),len(rows)):
            raise ValueError('Insufficient overlap with original callbacks')
    first,last=rows[0],rows[-1]
    span=last[1]-first[1]
    if span<=0 or last[5]<=first[5]:
        raise ValueError('No playback progress')
    intervals=len(rows)-1
    quality=last[5]-first[5]
    dropped=last[6]-first[6]
    if dropped>quality:
        raise ValueError('Inconsistent dropped counter')
    values=dict(callbacks=len(rows), matched=matched, span_us=span,
                submissions=last[0]-first[0], total_delta=quality, dropped_delta=dropped,
                callback_ms_max=0, present_ms_max=0, callback_over120=0, present_over120=0,
                submitted_without_callback=0, multi_with_refresh_gap=0, multi=0,
                drops_single=0, drops_multi=0, drops_rtp_equal=0, drops_rtp_excess=0,
                drops_rtp_short=0, drops_rtp_unknown=0, multi_no_drops=0,
                quality_ahead=0, quality_behind=0, gap_single=0, gap_multi=0,
                rtp_valid=0, rtp_steps=0, rtp_excess=0, submission_excess=0,
                raf_intervals=len(raf)-1, raf_over50=0, raf_max_ms=0)
    intervals_out=[]
    for a,b in zip(rows,rows[1:]):
        if b[0]<=a[0] or any(b[i]<a[i] for i in (1,3,4,5,6)):
            raise ValueError('Submission or quality clock reset')
        step=b[0]-a[0]
        p=b[1]-a[1]
        c=b[4]-a[4]
        values['callback_ms_max']=max(values['callback_ms_max'], c/1000)
        values['present_ms_max']=max(values['present_ms_max'], p/1000)
        values['callback_over120']+=int(c>120000)
        values['present_over120']+=int(p>120000)
        values['submitted_without_callback']+=step-1
        # A quality counter update is observed between two reads, not linked
        # to a particular submitted frame. Keep the different axes separate.
        quality_step=b[5]-a[5]
        drop_step=b[6]-a[6]
        values['quality_ahead']+=max(0,quality_step-step)
        values['quality_behind']+=max(0,step-quality_step)
        values['drops_multi' if step>1 else 'drops_single']+=drop_step
        values['multi_no_drops']+=int(step>1 and drop_step==0)
        if p>120000:
            values['gap_multi' if step>1 else 'gap_single']+=1
        # One interval may overlap two adjacent samples. Count each multi-step
        # interval once, never sum its duration as unique blocked time.
        start=bisect.bisect_right(raf,a[4])
        end=bisect.bisect_left(raf,b[4])
        nearby=max((raf[j]-raf[j-1] for j in range(max(1,start),min(len(raf),end+1))
                    if raf[j]>a[4] and raf[j-1]<b[4]), default=None)
        if step>1:
            values['multi']+=1
            values['multi_with_refresh_gap']+=int((nearby or 0)>50000)
        ticks=b[8]
        units=None
        if ticks is not None and ticks%1800==0 and ticks<=90000*10:
            units=ticks//1800
            values['rtp_valid']+=1
            values['rtp_steps']+=units
            values['rtp_excess']+=max(0,units-step)
            values['submission_excess']+=max(0,step-units)
        direction=('unknown' if units is None else 'equal' if units==step
                   else 'excess' if units>step else 'short')
        values['drops_rtp_'+direction]+=drop_step
        if (step>1 or p>120000 or c>120000 or b[6]!=a[6] or
                units is not None and units!=step or (nearby or 0)>50000):
            intervals_out.append(dict(frame=b[0],step=step,rtp_steps=units,
                presentation_us=p,callback_us=c,refresh_gap_us=nearby,
                total=b[5]-a[5],dropped=b[6]-a[6]))
    gaps=[b-a for a,b in zip(raf,raf[1:])]
    values.update(raf_max_ms=max(gaps)/1000,raf_over50=sum(x>50000 for x in gaps),
                  raf_p50_ms=_p(gaps,50)/1000,probe_p95_us=_p([x[7] for x in rows],95),
                  probe_max_us=max(x[7] for x in rows),
                  submit_hz=round(values['submissions']*1e6/span,3),
                  callback_hz=round(intervals*1e6/span,3),
                  rtp_unknown=intervals-values['rtp_valid'])
    return values,intervals_out


def calibration(folder, output):
    """Export all eight known-input trials including any unexpected outcomes."""
    rows=[]
    for kind in ('file','stream'):
        for i,blocked in enumerate((False,True,True,False),1):
            card=json.loads((folder/f'{kind}-{i}.json').read_bytes())
            if (card['kind']!=kind or card['blocked'] is not blocked or
                    (card['span'],card['width'],card['height'])!=(5000,1080,1920) or
                    card['hash']!='a307863b3e361d1cfcdfbe5ef378806c682cd3db922fb8b295a20c084a027c05' or
                    len(card['stalls'])!=(4 if blocked else 0)):
                raise ValueError('Mismatched test card')
            result,events=measure(card['trace'])
            rows.append(dict(kind=kind,position=i,delay_ms=85 if blocked else 0,
                             browser=card['browser'],source=card['source'][0],
                             source_drop=card['source'][1],target=card['target'][0],
                             target_drop=card['target'][1],events=len(events),**result))
    with output.open('x',encoding='utf8',newline='') as dest:
        writer=csv.DictWriter(dest,fieldnames=list(rows[0]),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    return rows


def audit_display(source, slots):
    from rtc_voice_experiment import audit
    tables=audit(source,slots,'WLAN')
    tables['display']=[]
    files={'display_probe':'sealed/rtc_display_probe.cjs','display_runner':'port.cjs'}
    probes={k:hashlib.sha256((source/v).read_bytes()).hexdigest() for k,v in files.items()}
    records=map(json.loads,(source/'ab.jsonl').read_bytes().splitlines())
    for w,p,r in zip(records,slots,tables['runs'],strict=True):
        active=p['arm']=='B'
        if (p['arm'] not in ('A','B') or p['mode'] not in ('ordinary','calibrated')
                or p['config']!='b4slice' or p.get('display')!=str(int(active))
                or w.get('display') is not active
                or any(w.get(k)!=v or p.get(k)!=v for k,v in probes.items())):
            raise ValueError('Display assignment mismatch at '+p['slot'])
        path=source/(w['key']+'-display.json')
        if not active:
            if path.exists() or w.get('display_sha256'):
                raise ValueError('Unexpected display trace in control arm')
            r['display_result']='off'
            continue
        if not path.is_file():
            r['display_result']='missing'
            continue
        data=path.read_bytes()
        if (w.get('display_sha256')!=hashlib.sha256(data).hexdigest() or
                len(data)>5000000):
            raise ValueError('Display integrity mismatch')
        record=json.loads(data)
        if record['run']!=r['run']:
            raise ValueError('Display run mismatch')
        frames=[f for f in tables['frames'] if f['run']==r['run']]
        try:
            metrics,events=measure(record['trace'],frames)
        except (KeyError,ValueError,TypeError):
            r['display_result']='unverified'
            continue
        r['display_result']='measured' if not metrics['rtp_unknown'] else 'partial'
        r.update({'display_'+k:v for k,v in metrics.items()})
        tables['display'].extend(dict(run=r['run'],**e) for e in events)
    return tables


def export_traces(source, tables, dest):
    """Export only bounded, numeric fields already accepted by the join."""
    with (dest/'display.jsonl.gz').open('xb') as stream:
        with gzip.GzipFile(filename='',mode='wb',fileobj=stream,mtime=0) as archive:
            for w,r in zip(map(json.loads,(source/'ab.jsonl').read_bytes().splitlines()),
                           tables['runs'],strict=True):
                if r['display_result'] not in ('measured','partial'):
                    continue
                data=(source/(w['key']+'-display.json')).read_bytes()
                if w['display_sha256']!=hashlib.sha256(data).hexdigest():
                    raise ValueError('Display changed after measurement')
                t=json.loads(data)['trace']
                entry=dict(run=r['run'],frames=t['frames'],refresh=t['refresh'])
                archive.write((json.dumps(entry,allow_nan=False,separators=(',',':'))+'\n').encode())
