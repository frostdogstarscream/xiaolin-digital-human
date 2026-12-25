"""Rebuild registered offline tables before producing a self-contained review.

Only numeric measurements and enumerated categories enter the local HTML.
Raw archives, connection data and arbitrary text never enter the page.
"""
from collections import defaultdict
from hashlib import sha256
from statistics import median
import json
from pathlib import Path
import tempfile

from rtc_lab_audit import require
from rtc_lab_series import restore
from rtc_loop_review import rows,by_slot,number,fields,equal_reports

# Label, registered order, directory, member prefix, archive.
BATCHES=(
    ('I',441,'loopback','I','b441-ice-records.zip'),
    ('J',442,'loopback','J','b442-collect-records.zip'),
    ('K',442,'retest','J','b442-retest.zip'),
    ('W',443,'loopback','W','b443-pulse-records.zip'),
    ('U',444,'loopback','U','b444-udp-records.zip'),
    ('Q',445,'loopback','Q','b445-ingress-records.zip'),
    ('V',446,'loopback','V','b446-ingress-records.zip'),
    ('H',447,'loopback','H','b447-direct-records.zip'),
    ('Y',449,'loopback','V','b449-ingress-records.zip'),
    ('N',452,'loopback','N','b452-direct-records.zip'),
    ('S',453,'loopback','S','b453-meter-records.zip'),
)
# Frozen reference data. A repeat run needs its own identifier.
ARCHIVES={
    'I': '7047f39d4e10f7973230d6ae5608b44fb20b41f9231011e1c75842b9eaad7211',
    'J': '522e93c32e49678e5af1b9622024d9abe3e650327c35ee83f0068a3b103bc231',
    'K': '145a765f0d1eee5d77fe76a29c000887f2f0d83a5bc47b088465be522c942f7b',
    'W': '0b569cd1338c532cd84ed56af1d60c06963a939c8ef913d9f88c6c05dfedcdc8',
    'U': '8515f798673b77a83ec7b41936eeb1c1b9bbc687e84ea844ab66e5bbdb3761ae',
    'Q': '61d798837ccbd3d00dc41c6b276c4d38bad0bc7b0faa23e70064c178d4969b7b',
    'V': 'b482355bea73038e7c3da018c0a211a896d032a8c3e9dac6e9396683e3f45340',
    'H': '5826a2afaa96140f9f80b1e627fd03417bf619a25799efc33bfd593342db0b2a',
    'Y': '5f0db20e898fe7664dc503b2893da6988d158cb8a72b6e6b4b9cb51ccf4c69b4',
    'N': 'fdbb407fa8178078a66e6c701a04c8b565b5c32daf9b1f1e9ec2c8710dfe4e80',
    'S': '91aec9735483bc8179e22171e537c9ca02d4b01a0f1d844705f35520bd7563c1',
}
TABLES={
    'avatar-engine-rtc-b441-locked.csv': '8d6d5ebfdd5b94f6f70d946c66a6ba60eb73a146df90656ee0ab3e35d255dacb',
    'avatar-engine-rtc-b442-locked.csv': 'ca615a75580e8069f72957d0517440e5f2516f0986923bde4676bba155d63cb9',
    'avatar-engine-rtc-b443-locked.csv': '46de5cf59e37e07ec22b9ab2f0fa41ad897924015ab1e2eec2088b55dbdec4f0',
    'avatar-engine-rtc-b444-locked.csv': '5e0b47b3bbcd2832745751233d9a76b4fa67759846c101d8b903440855852f25',
    'avatar-engine-rtc-b445-locked.csv': '2c5e814ce18018c92c9c426903956a40dfc53a1f1dc86a18dda1cb1f03f8234e',
    'avatar-engine-rtc-b446-locked.csv': '91df266ac3301d7c8b8e826e28c707af4068c70dbb84b2923c5561efa10eecd6',
    'avatar-engine-rtc-b447-locked.csv': 'a090f52dd8fc40284954a5e5392e7438c59243d0b8888db0c154d53203ecf955',
    'avatar-engine-rtc-b452-locked.csv': '31c91b8b11359de70c012c6712b50a0e8dcb3feeca4d64a9e72fd2487d5277f2',
    'avatar-engine-rtc-b453-locked.csv': '67d2dcd0ba8420ccb3bca3884db7914a88d40f99712fb235769c1fbb0b0ad7d4',
    'statistics.csv': '5df4190f35f12704622405772e8be5468048defa27629a6538d893984241897a',
    'events.csv': 'da6113c7752cb78c826b4d41e8b3e35f2fb53ba7ee05df1d68c88e222ab30efc',
}


def checked_archive(archive,key):
    require(0<archive.stat().st_size<=24*1024*1024,'raw size')
    actual=sha256(archive.read_bytes()).hexdigest()
    require(actual==ARCHIVES[key],'raw digest')
    return actual


def checked_table(path):
    # Permit Git line ending normalization, but no edits to values or ordering.
    data=path.read_text(encoding='utf8').encode('utf8')
    require(sha256(data).hexdigest()==TABLES[path.name],'input digest')


STATES={'measured','invalid','partial','missing','failed'}
PULSES={'quiet','quiet_udp','visibility','speech','between','wake'}
MODES={'clean','once','cluster','spaced'}


def choice(value,allowed):
    require(value in allowed,'unexpected category')
    return value


def column(row,name,allowed):
    return choice(row[name],allowed)


def indexed(root,table,known):
    result=defaultdict(list)
    for item in rows(root,table):
        require(item['slot'] in known,'unknown observation')
        result[item['slot']].append(item)
    return result


def phase(rows_,summary):
    result=[]
    seconds=rows_['seconds']
    hints=rows_['hints']
    duration=summary.get('duration',18)
    require(duration in (18,48),'duration')
    require([x['second']for x in seconds]==[str(i)for i in range(duration+1)] and
            [x['second']for x in hints]==[str(i)for i in range(1,duration+1)],'observation order')
    for i,e in enumerate(hints,1):
        t=fields(e,'second before after applied eligible receive_gap_ms present_gap_ms '
                   'freezeCount framesDropped framesDecoded video_lost audio_lost')
        for key in ('audio_mean','video_mean','audio_target','video_target','audio_minimum','video_minimum'):
            t[key]=number(e[key]) if e[key] else None
        a,b=seconds[i-1:i+1]
        t['conceal']=round((number(b['concealed'])-number(a['concealed']))/48,3)
        t['frozen']=number(b['frozen_ms'])-number(a['frozen_ms'])
        require(t['conceal']>=0 and t['frozen']>=0 and
                t['freezeCount']==number(b['freezes'])-number(a['freezes']),'increment')
        result.append(t)
    k=summary['cut']
    require(sum(x['freezeCount']for x in result[k:])==summary['later_freezes'] and
            abs(sum(x['frozen']for x in result[k:])-summary['later_frozen_ms'])<=1 and
            abs(sum(x['conceal']for x in result[k:])-summary['later_concealed_ms'])<=.02 and
            sum(x['applied']for x in result)==summary['applied'],'reconciliation')
    return result


def holds(root,code):
    records=rows(root,'runs')
    labels=by_slot(records)
    idx=[(name,indexed(root,name,labels))for name in ('seconds','hints')]
    # A stopped batch may contain only clean sessions. An absent hold table
    # is valid only when the verified records contain no injected events.
    with_pauses=any(e['state'] in ('measured','partial') and e['mode']!='clean' for e in records)
    if with_pauses or (root/'holds.csv').exists():
        idx.append(('holds',indexed(root,'holds',labels)))
    else:
        idx.append(('holds',defaultdict(list)))
    result=[]
    for e in records:
        t=base(e,code)
        t.update(duration=number(e['seconds']),mode=column(e,'mode',MODES),shift=number(e.get('offset_ms','0')),cut=number(e.get('cutoff','4')))
        result.append(t)
        if t['state']!='measured':
            continue
        t.update(fields(e,'first_ms submit_hz callback_hz max_gap_ms decode_hz later_frozen_ms later_freezes later_gap '
            'freezes frozen_ms concealed_ms later_concealed_ms clock_abs_p95_ms clock_coverage '
            'clock_signed_ms dropped loss_audio loss_video player applied return60'))
        require(t['duration']==(48 if code=='N' else 18),'series duration')
        tables={key:group[t['slot']]for key,group in idx}
        t['timeline']=phase(tables,t)
        t['queue']=[fields(x,'at first flushed done peak held')for x in tables['holds']]
        require(len(t['queue'])==number(e['holds']),'hold table')
    return result


def base(e,code):
    slot=e['slot']
    require(len(slot)==3 and slot[0]==code and slot[1:].isascii() and slot[1:].isdecimal(),'id')
    data=dict(slot=slot,state=column(e,'state',STATES))
    if 'group' in e:
        data.update(group=number(e['group']),arm=column(e,'contrast' if code=='Q'else 'arm',{'A','B'}))
    return data


def media(root,code):
    records=rows(root,'runs')
    labels=by_slot(records)
    sessions=indexed(root,'sessions',labels)
    probes=indexed(root,'probes',labels)
    units=indexed(root,'units',labels) if code=='Q'else {}
    result=[]
    for e in records:
        t=base(e,code)
        t.update(case=column(e,'case',PULSES))
        result.append(t)
        if t['state']!='measured':
            continue
        t.update(fields(e,'final_vote cancelled late switches preserved'))
        t['pulse_vote']=number(e['pulse_vote']) if e['pulse_vote'] else None
        t['steps']=[]
        for item in probes[t['slot']]:
            t['steps'].append(dict(fields(item,'position us probe_ms frames'),
                phase=column(item,'phase',{'none','answer','between'}),
                result=column(item,'result',{'confirmed','ineligible'}),switch=item['vote']!=''))
        t['paths']=[]
        for leg in sessions[t['slot']]:
            side=fields(leg,'leg first span fps video_loss audio_loss dropped freezes later close')
            side['route']=column(leg,'route',{'direct','udp','tcp'})
            if code in ('Q','V') and side['route']!='direct':
                side.update(fields(leg,'actual video_submitted video_missing video_tail_missing '
                                   'video_initial video_second audio_missing repair_missing'))
            if code=='Q' and side['route']!='direct':
                side['frames']=[]
                for b in units[t['slot']]:
                    if b['stream']=='video' and b['leg']==leg['leg'] and b['band']!='tail':
                        side['frames'].append([number(b[k])for k in
                            ('unit','begin_us','bytes','submitted','arrived','missing','max_wait_us')])
                require(sum(i[5]for i in side['frames'])==side['video_missing'] and
                        sum(i[3]for i in side['frames'])==side['video_submitted'],'loss')
            t['paths'].append(side)
        require(len(t['paths'])==2 and len(t['steps'])==t['final_vote'] and
                sum(i['switch']for i in t['steps'])==1 and t['steps'][-1]['switch'],'decision')
    return result


def ice(root,code):
    records=rows(root,'runs')
    table=indexed(root,'gather',by_slot(records))
    result=[]
    for e in records:
        t=base(e,'J' if code=='K' else code)
        t['items']=[]
        for r in table[t['slot']]:
            event=fields(r,'n ms accepts allocations')
            event.update(state=column(r,'state',{'candidate','retired','before_accept'}),
                         kind=column(r,'kind',{'tcp','udp','direct'}),
                         attempt=number(r.get('attempt','1')),wait=number(r.get('wait','0')),
                         purpose=choice(r.get('condition',e['case']),{'natural','once','continual','media','normal','reverse'}))
            t['items'].append(event)
        result.append(t)
    return result

def attach_traces(records,folders,root):
    """Report every observed frame in the same clock as the getStats samples."""
    from rtc_loop_review import capture
    units=by_slot(rows(root,'presentation'))
    sources={}
    for p in folders:
        for f in p.glob('[UHNS][0-9][0-9].json'):
            require(f.stem not in sources,'duplicate event source')
            sources[f.stem]=f
    samples=indexed(root,'seconds',units)
    play=indexed(root,'intervals',units)
    for item in records:
        if item['state']!='measured':
            continue
        slot=item['slot']
        series=samples[slot]
        intervals=play[slot]
        require(len(series)==len(intervals)==len(item['timeline'])+1,'window count')
        t0=number(series[0]['at'])
        for j,window in enumerate(item['timeline'],1):
            interval=intervals[j]
            end=number(series[j]['at'])-t0
            require(number(interval['elapsed_ms'])==end and j==number(interval['second']) and
                    abs(window['conceal']-number(interval['concealed'])/48)<.001,'audio sample')
            window.update(end=end,silent=number(interval['silent']),adjust=number(
                interval['insertedSamplesForDeceleration'])-number(interval['removedSamplesForAcceleration']))
        packet=json.loads(sources[slot].read_bytes())
        require(packet['slot']==slot,'source mismatch')
        trace=capture(packet['data'],item,units[slot])
        item['frames']=[[n,pt-t0*1000,now-t0*1000,dropped,skew] for n,pt,now,dropped,_,skew in trace]
        item.update(fields(units[slot],'submissions callbacks between initial after without_callback'))
        require(item['between']+item['initial']+item['after']==item['player'],'drops')



def add_recovery(data,r,status):
    size=len(data['timeline'])
    require(size==48 and len(status)==size and
            [number(t['second'])for t in status]==list(range(1,size+1)),'coverage')
    point=fields(r,'first_window right_censored relapsed end_ok final_ms missing '
                'final30_freezes final30_concealed audio_over150 video_over150')
    for key in ('returned_ms','verified_ms'):
        point[key]=number(r[key]) if r[key] else None
    streak=0
    confirmed=None
    relapse=0
    for s,t in zip(status,data['timeline'],strict=True):
        require(s['slot']==data['slot']==r['slot'] and number(s['ms'])==t['end'],'recovery link')
        values=[t[k+'_mean']for k in ('audio','video')]
        ready=t['second']>=point['first_window']
        valid=all(v is not None for v in values)
        good=(valid and max(values)<=100 and t['framesDecoded']>0 and t['conceal']==0 and
              t['audio_lost']==t['video_lost']==t['freezeCount']==0 and t['before']==t['after']==60)
        streak=streak+1 if ready and good else 0
        if confirmed is not None and not streak:
            relapse=1
        if confirmed is None and streak==3:
            confirmed=t['end']
        require(number(s['verified'])==valid and number(s['healthy'])==good and
                number(s['eligible'])==ready and number(s['streak'])==streak,'recovery criteria')
        t['streak']=streak
    require(point['final_ms']==data['timeline'][-1]['end'] and point['verified_ms']==confirmed and
            point['right_censored']==int(confirmed is None) and point['end_ok']==int(streak>=3) and
            point['relapsed']==relapse,'recovery confirmation')
    data['recovery']=point


def attach_recovery(records,root):
    summary=by_slot(rows(root,'recovery'))
    stable=indexed(root,'stable',summary)
    require(set(summary)=={e['slot'] for e in records},'recovery slots')
    for e in records:
        if e['state']=='measured':
            add_recovery(e,summary[e['slot']],stable[e['slot']])


def attach_progress(records,folders,root,reference,dest):
    from rtc_media_progress import checked_periods,WINDOWS,verify
    sessions=rows(root,'runs')
    checked_periods(sessions,rows(root,'pairs'),folders,root,dest)
    equal_reports(reference,dest)
    known=by_slot(sessions)
    for name,label in (('periods','changes'),('last_per_time','last')):
        series=indexed(dest,name,known)
        for item in records:
            block=series[item['slot']]
            require([number(r['end']) for r in block]==list(WINDOWS),'periods')
            periods=[]
            for r in block:
                require(r['arm']==item['arm'] and r['mode']==item['mode'] and
                        number(r['group'])==item['group'],'period owner')
                row=fields(r,'end callbacks paired coincident')
                row['status']=column(r,'status',{'sparse','no_reference','ok'})
                if row['status']=='ok':
                    require(75<=row['paired']<=row['callbacks'] and
                            row['paired']*10>=row['callbacks']*9,'period sample')
                    row.update(fields(r,'grid receive wait video audio lead'))
                    verify(row)
                periods.append(row)
            item[label]=periods
    for item in records:
        for a,b in zip(item['changes'],item['last'],strict=True):
            require(a['end']==b['end'] and a['callbacks']-b['callbacks']==a['coincident']
                    and b['coincident']==a['coincident'],'coincident frames')
    return len(list(dest.glob('*.csv')))


def attach_meter(records,root):
    lookup=by_slot(rows(root,'runs'))
    feedback=indexed(root,'meter',lookup)
    for item in records:
        if item['state']!='measured':
            continue
        slot=item['slot']
        group=feedback[slot]
        require(len(group)==len(item['timeline']),'feedback size')
        item.update(fields(lookup[slot],'readings feedback_bytes extra_bytes median_extra peak_bytes'))
        for i,(s,t) in enumerate(zip(group,item['timeline'],strict=True),1):
            require(number(s['second'])==i and number(s['calls'])==i+1 and
                    number(s['enabled'])==int(item['arm']=='B'),'feedback window')
            t.update(fields(s,'payload extra'))
            require(0<=t['extra']<t['payload'] and (t['extra']>0)==(item['arm']=='B'),'overhead')
        require(item['peak_bytes']==max(t['payload']for t in item['timeline']) and
                item['median_extra']==median(t['extra']for t in item['timeline']),'feedback distribution')
        require(item['readings']==len(group)+1 and
                item['feedback_bytes']==sum(t['payload'] for t in item['timeline']) and
                item['extra_bytes']==sum(t['extra'] for t in item['timeline']),'feedback totals')


def attach_stops(records,folders):
    """Keep incomplete connections separate from full measured media paths."""
    for trial in records:
        if trial['state']!='failed':
            continue
        name=trial['slot']+'.json'
        f,=[p/name for p in folders if (p/name).is_file()]
        packet=json.loads(f.read_bytes())
        require(packet['slot']==trial['slot'] and packet['rc']!=0,'stop')
        metadata=packet['data']
        trial['stops']=[]
        if 'sample_fault' in metadata:
            from rtc_loop_worker import SampleFailed
            trial['diagnosis']=SampleFailed(metadata['sample_fault']).code
        for leg in metadata.get('legs',[]):
            if leg.get('stage')!='receive':
                continue
            event=dict(route=column(leg,'expected',{'direct','udp','tcp'}),samples=len(leg.get('samples',[])),
                       released=leg.get('release',{}).get('closed') is True)
            if 'connect' in leg and leg['connect'].get('first') is not None:
                event['first']=number(leg['connect']['first'])
            if 'ingress' in leg:
                ingress=leg['ingress']
                units=[r for k in ('audio','video','repair') for r in ingress[k]]
                require(all(len(u)==6 and all(type(i)is int and i>=0 for i in u) and u[4]<=u[2] for u in units),
                        'ingress at stop')
                event.update(submitted=sum(u[2] for u in units),seen=sum(u[4] for u in units))
                require(event['submitted']==number(ingress['total']),'partial count')
            trial['stops'].append(event)


def pair_runs(records,compare):
    paired=0
    require(len(compare)*4==len(records),'groups')
    for n,g in enumerate(compare):
        group=records[4*n:4*n+4]
        require(group[0]['slot']==g['first'] and group[-1]['slot']==g['last'] and
                all(r['group']==n+1==number(g['group'])for r in group) and
                [r['arm']for r in group]==list('ABBA'),'order')
        clean=g['state']=='paired'
        if clean:
            require(all(r['state']=='measured'for r in group),'incomplete')
            paired+=1
        for r in group:
            r['paired']=clean
    return paired


def replay(docs,output,scratch,selected=BATCHES):
    """Check the tables even for failed trials. No worker process is launched."""
    import rtc_ice_audit as ice_test
    import rtc_ice_repeat_audit as retry
    import rtc_pulse_audit as pulse
    import rtc_gap_audit as gap
    import rtc_queue_audit as receive
    data={}
    for key,num,tag,prefix,filename in selected:
        base=f'engine-rtc-b{num}'+('-retest' if key=='K'else '')+'-1225'
        archive=output/base/filename
        reference=docs/f'rtc-b{num}-{tag}'
        registered=446 if key=='Y' else num
        lockfile=docs/f'avatar-engine-rtc-b{registered}-locked.csv'
        digest=checked_archive(archive,key)
        checked_table(lockfile)
        folders=restore(archive,scratch/key,prefix)
        dest=scratch/(key+'-tables')
        if key=='I':
            ice_test.audit(lockfile,folders,dest)
        elif key in ('J','K'):
            retry.audit(lockfile,folders,dest,selector=key=='K')
        elif key=='W':
            pulse.audit(lockfile,folders,dest)
        elif key=='S':
            from rtc_meter_audit import audit as meter
            meter(lockfile,folders,dest)
        elif key in ('Q','V','Y'):
            receive.audit(lockfile,folders,dest,retest=key!='Q')
        else:
            require(key in ('H','U','N'),'batch')
            gap.audit(lockfile,folders,dest,direct=key!='U',settle=key=='N')
        equal_reports(reference,dest)
        make=ice if num<443 else holds if key in ('H','U','N','S')else media
        records=make(dest,prefix)
        if key in ('W','V','Q','Y'):
            attach_stops(records,folders)
        if key in ('H','U','N','S'):
            attach_traces(records,folders,dest)
        added=0
        if key=='N':
            attach_recovery(records,dest)
            added=attach_progress(records,folders,dest,docs/'rtc-b454-progress',scratch/'N-progress')
        if key=='S':
            attach_meter(records,dest)
        require([x['slot']for x in records]==[f'{prefix}{i:02}' for i in range(1,len(records)+1)],'slots')
        paired=pair_runs(records,rows(dest,'pairs')) if num>=443 else 0
        data[key]=dict(records=records,matched=paired,tables=added+len(list(dest.glob('*.csv'))),
                       digest=digest)
    return data



def timing(docs):
    """Load only reconciled B4.50 aggregates. Keep these out of loopback totals."""
    checked_table(docs/'rtc-b450-history'/'statistics.csv')
    known={'all','direct','relay_udp','design','other'}
    keys=('runs','windows','valid','signals','freezes','earlier','current','none',
          'unknown','prior_diff','freeze_windows','frozen_ms','prior_diff_ms')
    result={}
    for row in rows(docs/'rtc-b450-history','statistics'):
        group=row['group']
        if group not in known:
            continue
        require(group not in result,'timing duplicate')
        v=fields(row,' '.join(keys))
        require(all(type(n) is int and n>=0 for n in v.values()) and
                sum(v[k]for k in ('earlier','current','none','unknown'))==v['freezes'] and
                v['valid']<=v['windows'] and v['prior_diff']<=v['freezes'] and
                v['prior_diff_ms']<=v['frozen_ms'],'timing totals')
        result[group]=v
    require(set(result)==known,'timing scope')
    for a,b in [('direct','relay_udp'),('design','other')]:
        require(all(result[a][k]+result[b][k]==result['all'][k]for k in keys),'timing splits')
    waitfile=docs/'rtc-b451-wait'/'events.csv'
    checked_table(waitfile)
    result['receipt']=wait_summary(rows(waitfile.parent,waitfile.stem))
    return result


def wait_summary(items):
    from statistics import median
    counts=defaultdict(list)
    seen=set()
    for e in items:
        row=fields(e,'callback step present receive before after')
        if row['receive']<0:
            require(e['consumed']=='','reversed receipt')
            continue
        row['consumed']=number(e['consumed'])
        require(row['callback']>1 and row['step']>0 and row['before']>=0 and row['after']>=0 and
                row['before']-row['after']==row['receive']-row['present']==row['consumed'],'wait')
        stamp=e['batch'],e['slot'],row['callback']
        require(stamp not in seen,'repeat receipt')
        seen.add(stamp)
        if row['step']==1 and row['receive']>=220:
            counts['long' if row['present']>120 else 'short'].append((stamp[:2],row))
    require(set(counts)=={'long','short'},'receipt coverage')
    fields_=('present','receive','before','after','consumed')
    return {key:dict(events=len(rows_),sessions=len({s for s,_ in rows_}),
                  **{k:median(r[k]for _,r in rows_)for k in fields_})
                  for key,rows_ in counts.items()}


def render(data,dest,historical):
    required={x[0]for x in BATCHES}
    require(set(data)==required,'missing series')
    content=json.dumps(dict(series=data,history=historical),ensure_ascii=True,allow_nan=False,separators=(',',':'))
    require(not any(v in content for v in ('<','>','&','\\','http:','https:','@')),'unsafe data')
    template=Path(__file__).with_suffix('.html').read_text(encoding='utf8')
    require(template.count('__AUDITED__')==1,'template')
    with dest.open('x',encoding='utf8',newline='\n') as f:
        f.write(template.replace('__AUDITED__',content))


def generate(docs,output,dest):
    with tempfile.TemporaryDirectory()as temp:
        data=replay(docs,output,Path(temp))
    render(data,dest,timing(docs))
    return data


if __name__=='__main__':
    import argparse
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('docs',type=Path)
    cli.add_argument('output',type=Path)
    cli.add_argument('dest',type=Path)
    args=cli.parse_args()
    checked=generate(args.docs,args.output,args.dest)
    print(sum(len(v['records'])for v in checked.values()),'runs',
          sum(v['tables']for v in checked.values()),'recomputed tables')
