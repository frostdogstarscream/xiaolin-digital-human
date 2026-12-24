"""Compare existing direct WebRTC counters with passive Windows notification timestamps."""
import hashlib
import json

from rtc_nic_probe import clock_interval, numeric
from rtc_receiver_join import inspect_gaps
from rtc_wlan_probe import NOTICE_MAX, NOTICE_NAMES


def radio_timing(trace, device):
    if (not isinstance(trace,dict) or set(trace)!={'begin','end','events','overflow','callback_error'}
            or trace['overflow'] is not False or trace['callback_error'] is not False
            or not isinstance(trace['events'],list) or len(trace['events'])>NOTICE_MAX):
        raise ValueError("Invalid radio witness")
    begin,end=trace['begin'],trace['end']
    if any(not isinstance(x,list) or len(x)!=2 or not all(numeric(v) for v in x) for x in (begin,end)):
        raise ValueError("Invalid radio boundary")
    if not 10000<=end[0]-begin[0]<=645000 or abs(end[0]-begin[0]-end[1]+begin[1])>16:
        raise ValueError("Discontinuous receiver clock")
    if not begin[0]<=device['samples'][0][0]<=device['samples'][-1][1]<=end[0]:
        raise ValueError("Radio did not cover interface observation")
    previous=begin
    out=[]
    for row in trace['events']:
        if (not isinstance(row,list) or len(row)!=3 or not all(numeric(v) for v in row)
                or row[-1] not in NOTICE_NAMES or abs(row[0]-begin[0]-row[1]+begin[1])>16
                or not all(previous[i]<=row[i]<=end[i] for i in (0,1))):
            raise ValueError("Out of order or unknown notification")
        previous=row
        out.append(dict(elapsed_ms=row[0]-begin[0],code=row[2],kind=NOTICE_NAMES[row[2]]))
    return out


def association(trace,events,windows,clock):
    """Report coarse co-occurrence. No packet or scan duration is observable."""
    t0=trace['begin'][0]
    length=trace['end'][0]-t0
    stamps=[r['elapsed_ms'] for r in events if r['code'] in (7,8,26)]
    width=clock['uncertainty_ms']
    offset=clock['offset_ms']
    if not all(type(v) is int for v in (width,offset)) or not 0<=width<=200:
        raise ValueError("Unverified cross-clock interval")
    out=[]
    for w in windows:
        dt=w.get('window_ms')
        if (not numeric(dt) or not 500<=dt<=1800 or not numeric(w.get('time_ms'))
                or w.get('route_id')!=1 or w.get('tx_final')
                or not all(numeric(w.get(k)) for k in ('audio_lost','video_lost','freezeCount'))):
            continue
        # Use only window end times where the entire comparison band and
        # its timing uncertainty are observed. Do not leak into the next run.
        t=w['time_ms']-offset-t0
        if t-width-1000<0 or t+width+4000>length:
            continue
        diffs=[t-s for s in stamps]
        matched=any(d-width>=-4000 and d+width<=1000 for d in diffs)
        border=any(d+width>=-4000 and d-width<=1000 for d in diffs)
        category=('no_notices' if not stamps else 'near' if matched else
                  'uncertain' if border else 'other')
        entry=dict(window=w['window'],time_ms=t,group=category,
                   dt_ms=dt,nearest_delta_ms=min(diffs,key=abs) if diffs else None,
                   burst=int(w['video_lost']>=100 or w['audio_lost']>=5))
        entry.update({k:w.get(k) for k in ('receive_gap_ms','send_gap_ms','video_lost',
                                         'audio_lost','freezeCount','freeze_ms')})
        out.append(entry)
    return out


def usable(total):
    dt=total.get('median_interval_ms')
    return (dt is not None and 40<=dt<=60 and total['page_ms']>=10000
            and total['measured_ms']*10>=total['page_ms']*9
            and total['valid']*10>=(total['samples']-1)*9)


def audit_radio(source,plans):
    from rtc_voice_experiment import audit
    tables=audit(source,plans,'WLAN')
    probes={'receiver_probe':'sealed/rtc_receiver_clock.cjs','nic_probe':'sealed/rtc_fast_nic.py',
            'nic_base':'sealed/rtc_nic_probe.py','radio_probe':'sealed/rtc_wlan_probe.py',
            'harness':'port.cjs'}
    hashes={k:hashlib.sha256((source/name).read_bytes()).hexdigest() for k,name in probes.items()}
    for key in ('receiver','notices','association'):
        tables[key]=[]
    attempts=[json.loads(s) for s in (source/'ab.jsonl').read_bytes().splitlines()]
    for n,(w,p,r) in enumerate(zip(attempts,plans,tables['runs'],strict=True)):
        expected='idle' if n==0 else 'radio'
        if (p['slot']!=f'V{n:02d}' or p['config']!='b4slice' or n>3
                or p['mode']!=expected or p['period_ms']!='50' or w.get('period_ms')!=50
                or p['standby_seconds']!=('47' if n==0 else '480')
                or any(p.get(k)!=digest or w.get(k)!=digest for k,digest in hashes.items())):
            raise ValueError("Unexpected wireless timing plan")
        run=r['run']
        path=source/(w['key']+'-nic.json')
        r['radio_verdict']='absent'
        if not path.is_file():
            continue
        data=json.loads(path.read_bytes())
        if data.get('run')!=run:
            raise ValueError('Wrong radio run')
        try:
            frames=[f for f in tables['frames'] if f['run']==run]
            if not frames or not data.get('browser') or not data.get('device'):
                continue
            total,gaps,_=inspect_gaps(frames,data['device'],data['browser'],50)
            events=radio_timing(data['wireless'],data['device'])
            clock=clock_interval(data['clock'])
            windows=[a for a in tables['media'] if a['run']==run]
            joined=association(data['wireless'],events,windows,clock)
        except (ValueError,KeyError,IndexError,TypeError):
            r['radio_verdict']='invalid'
            continue
        waits=[v for v in tables.get('idle',[]) if v['run']==run]
        complete=(usable(total) and r['status']=='ok' and r['route_ok']==1 and r['questions']==6 and
                  len(waits)==1 and waits[0]['seconds']>=int(p['standby_seconds']) and
                  len(joined)>=int(p['standby_seconds'])*.9)
        r.update(radio_verdict='measured' if complete else 'partial',radio_events=len(events),
                 radio_uncertainty=clock['uncertainty_ms'],radio_offset=clock['offset_ms'],
                 radio_windows=len(joined),nic_period=50,nic_median=total['median_interval_ms'],
                 nic_valid=total['valid'],nic_intervals=total['samples']-1,
                 nic_run_ms=total['measured_ms'],nic_page_ms=total['page_ms'],
                 nic_verdict='measured',nic_events=len(gaps))
        for key,items in [('receiver',gaps),('notices',events),('association',joined)]:
            tables[key].extend(dict(run=run,**x) for x in items)
    return tables
