"""Build a self-contained, numeric-only playback inspection from audited runs.

Input is a lab manifest with reversible timing/frequency counts. Never embed
the source archive, credentials, absolute addresses, SDP or free text.
"""
import csv
from hashlib import sha256
import json
import math
from pathlib import Path
from zipfile import ZipFile

from rtc_display_audit import measure
from rtc_lab_audit import require, MODES
from rtc_media_clock import metrics

BATCHES={'profile':('C','rtc-b437-loopback'),'pacing':('L','rtc-b433-loopback'),
         'repeat':('S','rtc-b437-repeat')}
STATES=('measured','failed','invalid','partial','missing')


def rows(folder,name):
    with (folder/(name+'.csv')).open(encoding='utf8',newline='') as f:
        return list(csv.DictReader(f))


def by_slot(items):
    lookup={r['slot']:r for r in items}
    require(len(lookup)==len(items),'duplicate_slot')
    return lookup


def number(value):
    require(type(value) in (str,float,int) and math.isfinite(float(value)),'invalid_metric')
    value=float(value)
    return int(value) if value.is_integer() else value


def fields(row,names):
    return {k:number(row[k]) for k in names.split()}


def capture(data,summary,element):
    """Join by presentation counter, including multiple submissions per callback."""
    trace=data['trace']
    timed,_=measure(trace)
    points={j['frame']:j for j in data['joined']}
    require(len(points)==len(data['joined'])==len(trace['frames'])==number(element['callbacks']),'callback_count')
    clocks=metrics(data['joined'],len(points))
    require(abs(clocks['clock_coverage']-number(summary['clock_coverage']))<1e-5,'coverage')
    require(abs(timed['submit_hz']-number(summary['submit_hz']))<.002 and
            abs(timed['present_ms_max']-number(summary['max_gap_ms']))<.01,'submission')
    raw=[]
    for n,pt,_,_,now,_,dropped,_,rtp in trace['frames']:
        j=points[n]
        require(abs(j['presentation_ms']-pt/1000)<=.501,'paired_frame')
        offset=j['clock_difference_ms']
        raw.append([number(n),number(pt),number(now),number(dropped),
                    number(rtp) if rtp is not None else None,number(offset) if offset is not None else None])
    require(raw[-1][0]-raw[0][0]==number(element['submissions']) and
            raw[-1][3]-raw[0][3]==number(element['between']),'playout')
    return raw


def windows(data,summary,samples,intervals):
    count=int(summary['seconds'])+1
    require(count==len(data['samples'])==len(samples)==len(intervals),'windows')
    sequence=[]
    prev=None
    for i,src in enumerate(data['samples']):
        window,interval=samples[i],intervals[i]
        a,v=src['audio'],src['video']
        require(number(window['second'])==number(interval['second'])==i and number(window['at'])==src['at']
                and v['framesDecoded']==number(window['decoded']) and v['framesDropped']==number(window['dropped'])
                and v['freezeCount']==number(window['freezes'])
                and round(v['totalFreezesDuration']*1000)==number(window['frozen_ms'])
                and a['concealedSamples']==number(window['concealed']),'counters')
        row=fields(window,'at decoded dropped freezes frozen_ms audio_loss video_loss concealed target current')
        row.update(fields(interval,'silent other packet_delta'))
        row['buffer_ms']=None if not interval['buffer_ms'] else number(interval['buffer_ms'])
        for key in ('decoded','dropped','freezes','frozen_ms','concealed','audio_loss','video_loss'):
            row[key]=row[key]-(prev[key] if prev else 0)
        require(row['concealed']==row['silent']+row['other'],'audio_delta')
        sequence.append(row)
        prev=fields(window,'decoded dropped freezes frozen_ms concealed audio_loss video_loss')
    require(sum(r['freezes'] for r in sequence)==number(summary['freezes']) and
            sum(r['dropped'] for r in sequence)==number(summary['dropped']) and
            sum(r['frozen_ms'] for r in sequence)==number(summary['frozen_ms']) and
            abs(sum(r['concealed'] for r in sequence[1:])/48-number(summary['concealed_later_ms']))<.01,'totals')
    return sequence


def batch(name,folder,archive):
    prefix=BATCHES[name][0]
    runs=rows(folder,'runs')
    by_slot(runs)
    element=by_slot(rows(folder,'presentation'))
    pairs=rows(folder,'pairs')
    require(len(pairs)*4==len(runs),'groups')
    seconds=rows(folder,'seconds')
    intervals=rows(folder,'intervals')
    result=[]
    with ZipFile(archive) as z:
        names=[k for k in z.namelist() if Path(k).name!='plan.json']
        lookup={Path(k).stem:k for k in names}
        require(len(lookup)==len(names) and set(lookup)=={r['slot'] for r in runs if r['state']!='missing'},'archive')
        for index,row in enumerate(runs):
            code=row['slot']
            pair=pairs[index//4]
            group=runs[4*(index//4):4*(index//4)+4]
            require(code[0]==prefix and code[1:].isdecimal() and len(code)==3 and
                    row['mode'] in MODES and row['state'] in STATES and row['arm']=='ABBA'[index%4]
                    and row['position']==str(1+index%4) and row['group']==pair['group']
                    and pair['first']==group[0]['slot'] and pair['last']==group[-1]['slot']
                    and row['mode']==pair['mode'],'order')
            good=all(r['state']=='measured' for r in group)
            aligned=good and all(len({r[k] for r in group})==1
                                 for k in ('recipe','browser','python','aiortc','av','gpu'))
            require(aligned==(pair['state']=='paired'),'pairing')
            view=dict(slot=code,arm=row['arm'],group=number(row['group']),mode=row['mode'],
                      state=row['state'],paired=aligned,seconds=number(row['seconds']))
            result.append(view)
            if row['state']=='missing':
                continue
            key=lookup[code]
            require(z.getinfo(key).file_size<8_000_000,'record_size')
            raw=z.read(key)
            require(sha256(raw).hexdigest()==row['digest'],'digest')
            pkt=json.loads(raw)
            data=pkt['data']
            require(pkt['slot']==code,'identity')
            if row['state']=='failed':
                require(pkt['rc']!=0,'failed')
                view['missing_relay']=bool(data.get('stage')=='offer' and data.get('relay',{}).get('allocations')==0)
                continue
            if row['state'] not in ('measured','partial'):
                continue
            require(pkt['rc']==0 and data['mode']==row['mode'] and row['route']==data['route']
                    and data['duration']==view['seconds'] and element[code]['state']=='observed','receipt')
            view.update(fields(row,'first_ms submit_hz decode_hz callback_hz max_gap_ms freezes frozen_ms '
                               'dropped loss_video loss_audio clock_coverage concealed_later_ms video_kbps'))
            if row['state']=='measured':
                view['clock_abs_p95_ms']=number(row['clock_abs_p95_ms'])
            view.update(fields(element[code],'initial between after player_drops callbacks submissions'))
            view['frame']=capture(data,row,element[code])
            view['win']=windows(data,row,[r for r in seconds if r['slot']==code],
                                [r for r in intervals if r['slot']==code])
    return result


def build(docs,archives,dest,*,routes=None):
    payload={k:batch(k,docs/BATCHES[k][1],v) for k,v in archives.items()}
    if routes is not None:
        payload['routes']=routes
    source=Path(__file__).with_name('rtc_loop_review.html').read_text(encoding='utf8')
    encoded=json.dumps(payload,ensure_ascii=True,allow_nan=False,separators=(',',':')).replace('<',r'\u003c')
    require(source.count('__LOOP_RECORDS__')==1,'template')
    dest.parent.mkdir(parents=True,exist_ok=True)
    with dest.open('x',encoding='utf8',newline='') as out:
        out.write(source.replace('__LOOP_RECORDS__',encoded))
    return payload


ARCHIVES={'pacing':('433','b433-lab-records.zip','rtc-b433-loopback'),
          'profile':('437','b437-lab-records.zip','rtc-b437-loopback'),
          'repeat':('437','b437-repeat.zip','rtc-b437-repeat'),
          'origin':('438','b438-route-records.zip','rtc-b438-loopback'),
          'proof':('439','b439-path-records.zip','rtc-b439-loopback')}


def restore(path,work):
    """Never extract arbitrary archive members to the filesystem."""
    import re
    work.mkdir()
    with ZipFile(path) as z:
        entries=z.infolist()
        require(0<len(entries)<=250 and sum(x.file_size for x in entries)<=64000000,'size')
        seen=set()
        for item in entries:
            match=re.fullmatch(r'((?:series|extra|run)[0-9]{2})/(plan|[LSCRP][0-9]{2})\.json',item.filename)
            require(match and item.filename==item.orig_filename and item.filename not in seen
                    and item.file_size<=8000000,'entry')
            seen.add(item.filename)
            dest=work/match[1]
            dest.mkdir(exist_ok=True)
            (dest/(match[2]+'.json')).write_bytes(z.read(item))
    return sorted(work.iterdir())


def equal_reports(reference,replay):
    files=sorted(p.name for p in reference.glob('*.csv'))
    require(files and files==sorted(p.name for p in replay.glob('*.csv')),'tables')
    for name in files:
        require((reference/name).read_text(encoding='utf8')==(replay/name).read_text(encoding='utf8'),
                'difference '+name)


def replay(docs,paths,scratch):
    """Recompute every published table from the registered order and packets."""
    import rtc_lab_audit as lab
    import rtc_profile_audit as profile
    import rtc_route_audit as route
    import rtc_path_audit as proof

    extracted={}
    for name,path in paths.items():
        version,_,folder=ARCHIVES[name]
        target=scratch/folder
        batches=extracted[name]=restore(path,scratch/name)
        lock=docs/f'avatar-engine-rtc-b{version}-locked.csv'
        if name=='pacing':
            plans=lab.schedule(lock)
            records,keys=lab.load_batches(batches,plans)
            data=[lab.mark(p,records.get(p['slot']),keys.get(p['slot'])) for p in plans]
            profile.tables(data,records,target)
        elif name=='profile':
            profile.audit(lock,'main',batches,target)
        elif name=='repeat':
            profile.audit_supplement(lock,'main',extracted['profile'],
                                     docs/'avatar-engine-rtc-b437-repeat.csv',batches,target)
        elif name=='origin':
            route.audit(lock,batches,target)
        else:
            proof.audit(lock,batches,target)
        equal_reports(docs/folder,target)


def choice(v,allowed):
    require(v in allowed,'choice')
    return v


def optional(row,valid):
    return {key:number(row[key]) for key in valid.split() if row.get(key) not in ('',None)}


def route_batch(docs,key):
    import rtc_path_audit
    import rtc_route_audit
    proof=key=='proof'
    plan=rtc_path_audit.schedule() if proof else rtc_route_audit.schedule()
    folder=docs/ARCHIVES[key][2]
    runs=rows(folder,'runs')
    require(len(plan)==len(runs),'route_count')
    segments=rows(folder,'sessions')
    signals=rows(folder,'probes')
    groups={r['group']:r['state']=='paired' for r in rows(folder,'pairs')} if proof else {}
    result=[]
    for expected,r in zip(plan,runs):
        require(all(r[k]==v for k,v in expected.items()),'route_id')
        code=expected['slot']
        view=dict(expected,state=choice(r['state'],STATES),paired=groups.get(r.get('group'),False))
        result.append(view)
        if view['state']!='measured':
            continue
        view.update(fields(r,'wait blocked switches'))
        view.update(optional(r,'confirmed checked late preserved probes freezes dropped'))
        legs=[]
        for item in segments:
            if item['slot']!=code:
                continue
            leg=fields(item,'leg blocked elapsed close')
            leg.update(optional(item,'blocked_ms discarded_checks first span fps frames decoded audio_packets '
                                     'audio_loss video_loss freezes dropped concealed later'))
            leg['route']=choice(item['route'],('udp','tcp','direct'))
            leg['probes']=[]
            for probe in signals:
                if probe['slot']!=code or number(probe['leg'])!=leg['leg']:
                    continue
                point=optional(probe,'at vote bindings allocations probe_ms frames decoded audio_packets '
                                     'sampled_ms frozen dropped compensated probe_0_ms probe_1_ms')
                point['label']=choice(probe['label'],('direct','relay','recovered','cooldown','busy','interrupt'))
                for tier in ('0','1'):
                    k='probe_'+tier+'_reason'
                    if probe.get(k):
                        point[k]=choice(probe[k],('confirmed','timeout','ineligible','unverified','unavailable'))
                leg['probes'].append(point)
            legs.append(leg)
        require(len(legs)==number(r['legs']) and sum(x['blocked'] for x in legs)==view['blocked'],'legs')
        require(sum('vote'in p for x in legs for p in x['probes'])==view['switches'],'switches')
        view['legs']=legs
    return result


def generate(docs,output,dest):
    from tempfile import TemporaryDirectory
    archives={k:output/('engine-rtc-b'+n+'-1225')/name for k,(n,name,_) in ARCHIVES.items()}
    with TemporaryDirectory(prefix='recheck-lab-') as tmp:
        scratch=Path(tmp)
        replay(docs,archives,scratch)
        routes={k:route_batch(scratch,k) for k in ('origin','proof')}
        return build(scratch,{k:archives[k] for k in BATCHES},dest,routes=routes)


if __name__=='__main__':
    import argparse
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('docs',type=Path)
    cli.add_argument('output',type=Path)
    cli.add_argument('dest',type=Path)
    args=cli.parse_args()
    records=generate(args.docs,args.output,args.dest)
    print(sum(len(records[k]) for k in BATCHES),'playback',
          sum(len(v) for v in records['routes'].values()),'routing')
