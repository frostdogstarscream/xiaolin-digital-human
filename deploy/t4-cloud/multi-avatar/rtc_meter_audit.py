"""Check paired trace-on/trace-off samples using the same native receiver report."""
import csv
import json
from statistics import median

from rtc_gap_audit import INPUTS,evaluate,check_queue,windows
from rtc_lab_audit import load_batches,mark,require,count,export_tables,write_csv
from rtc_lab_playout import display_table,export

FIELDS=set("""playout_meter playout_epoch playout_sequence playout_idle playout_playing
    playout_before_ms playout_after_ms audio_emitted video_emitted audio_clock_hz audio_concealed
    audio_silent audio_removed audio_inserted audio_buffer_us video_buffer_us audio_target_us
    video_target_us audio_minimum_us video_minimum_us""".split())
REQUIRED=INPUTS|{'rtc_direct_hold.py','rtc_meter_audit.py','rtc_meter_lab.cjs'}


def schedule():
    return [dict(slot=f'S{i*4+j:02}',position=str(j),group=str(i+1),mode=m,seconds='18',
                 arm=a,config=a,offset_ms='0',cutoff='4')
            for i,m in enumerate(('clean','cluster','cluster','clean'))
            for j,a in enumerate('ABBA',1)]


def size(row):
    envelope=dict(type='media_metrics',metrics=row)
    return len(json.dumps(envelope,allow_nan=False,separators=(',',':')).encode())


def check_meter(stream,plan):
    seq=stream['samples']
    enabled=plan['arm']=='B'
    # Both sides keep the same graded controller. A and B in this experiment
    # refer only to the extra measurements in each feedback packet.
    base=dict(plan,arm='A',config='A')
    columns=windows(stream,base)
    result=[]
    for i,s in enumerate(seq):
        gap=s['gap']
        row=gap['row']
        require(gap['enabled'] is enabled and count(gap['calls']) and gap['calls']==i+1,'sample count')
        require(count(gap['bytes']),'envelope')
        if not i:
            require(row is None and gap['bytes']==0,'baseline')
            continue
        require(all(type(n)is int for n in row.values()) and size(row)==gap['bytes'],'feedback')
        require((FIELDS & row.keys())==(FIELDS if enabled else set()),'meter fields')
        core={k:v for k,v in row.items()if k not in FIELDS}
        observation=dict(slot=plan['slot'],second=i,enabled=int(enabled),calls=i+1,
                         payload=size(row),extra=size(row)-size(core))
        if enabled:
            expected=dict(playout_meter=1,playout_epoch=1,playout_sequence=i+1,playout_idle=1,
                          playout_playing=1,audio_clock_hz=48000,playout_before_ms=gap['before'],
                          playout_after_ms=gap['after'])
            for kind in ('audio','video'):
                now,prior=s[kind],seq[i-1][kind]
                expected[kind+'_emitted']=now['jitterBufferEmittedCount']-prior['jitterBufferEmittedCount']
                for metric,attr in [('buffer','mean'),('target','target'),('minimum','minimum')]:
                    actual=row[kind+'_'+metric+'_us']
                    wanted=columns[i-1][kind+'_'+attr]
                    require(wanted is not None and actual>=0 and abs(round(wanted*1000)-actual)<=1,
                            'queue increment')
            for key,source in [('concealed','concealedSamples'),('silent','silentConcealedSamples'),
                               ('inserted','insertedSamplesForDeceleration'),('removed','removedSamplesForAcceleration')]:
                expected['audio_'+key]=s['audio'][source]-seq[i-1]['audio'][source]
            require(all(row[k]==v and v>=0 for k,v in expected.items()),'counter or setting')
            observation.update({k:row[k]for k in sorted(FIELDS)})
        result.append(observation)
    return result


def score(stream,plan):
    summary=evaluate(stream,dict(plan,arm='A',config='A'))
    rows=check_meter(stream,plan)
    require(len(rows)==18,'feedback count')
    summary.update(readings=rows[-1]['calls'],feedback_bytes=sum(x['payload']for x in rows),
                   extra_bytes=sum(x['extra']for x in rows),
                   median_extra=median(x['extra']for x in rows),peak_bytes=max(x['payload']for x in rows))
    return summary


def audit(lock,folders,dest):
    plans=schedule()
    with lock.open(encoding='utf8',newline='') as f:
        require(list(csv.DictReader(f))==plans,'lock')
    prior=None
    for folder in folders:
        hashes=json.loads((folder/'plan.json').read_bytes())['files']
        require(REQUIRED<=hashes.keys() and (prior is None or hashes==prior),'inputs')
        prior=hashes
    data,ids=load_batches(folders,plans)
    runs,details,holds,hints=[],[],[],[]
    for item in plans:
        name=item['slot']
        row=mark(item,data.get(name),ids.get(name),reviewer=score)
        runs.append(row)
        if row['state'] in ('measured','partial'):
            source=data[name]['data']
            details.extend(check_meter(source,item))
            holds.extend(dict(slot=name,**e)for e in check_queue(source,item['mode'],0))
            hints.extend(windows(source,dict(item,arm='A',config='A')))
    runs,pairs=export_tables(runs,data,dest)
    display_table(runs,data,dest)
    export(runs,data,dest)
    for k,values in [('meter',details),('holds',holds),('hints',hints)]:
        if values:
            write_csv(dest/(k+'.csv'),values)
    return runs,pairs
