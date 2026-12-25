"""Validate isolated 4090 loopback controls, keeping every failed and missing slot."""
import csv
import hashlib
import json
import math
from pathlib import Path
from statistics import median

from rtc_display_audit import measure
from rtc_media_clock import metrics


MODES = ('direct','udp','tcp','rate_only','stall_only','weak')
MEDIA = {'card.mp4':'a307863b3e361d1cfcdfbe5ef378806c682cd3db922fb8b295a20c084a027c05',
         'year.pcm':'e225caad1e191c604f15eeee6508c549d7dcf116ee9466e8859c1fbb7c624fba'}
KEYS = ('submit_hz','callback_hz','decode_hz','dropped','freezes','frozen_ms',
        'max_gap_ms','loss_video','loss_audio','concealed_ms','concealed_later_ms',
        'clock_abs_p95_ms','video_kbps','sliced','rtt_peak','queue_peak','close_ms')


def require(test, reason):
    if not test:
        raise ValueError(reason)


def schedule(path):
    with path.open(encoding='utf8',newline='') as fp:
        rows = list(csv.DictReader(fp))
    require(len(rows)==48,'count')
    order = MODES + tuple(reversed(MODES))
    for i,row in enumerate(rows):
        arm = 'ABBA'[i%4]
        mode = order[i//4]
        expected = dict(slot=f'L{i+1:02}',group=str(i//4+1),position=str(i%4+1),
                        mode=mode,seconds='14' if mode in MODES[:3] else '20',
                        arm=arm,config='smooth' if arm=='A' else 'slice')
        require(row==expected,'sequence')
    return rows


def number(x):
    return type(x) in (int,float) and math.isfinite(x) and x>=0


def count(x):
    return type(x) is int and x>=0


def path_check(record, expected):
    require(record['route']==expected and record['peer_loop'] is True
            and record['bound_loop'] is True and record['status']=='connected','connection')
    verified = 0
    for s in record['samples']:
        require(s['samePair'] is True and s['remoteLoop'] is True and s['protocol']=='udp'
                and s['ice'] in ('connected','completed') and s['nominated'] is True
                and s['dtls']=='connected' and s['state'] in ('succeeded','in-progress')
                and s['connected'] is (s['state']=='succeeded'),'candidate')
        verified += int(s['connected'])
        if expected=='direct':
            require(s['local'] in ('host','prflx') and s['relay'] is None,'direct')
        else:
            require(s['local']=='relay' and s['relay']==expected,'relay')
    require(verified>0,'unverified')
    if expected=='direct':
        require('turn' not in record,'unexpected_relay')
    else:
        relay = record['turn']
        require(all(count(relay[k]) and relay[k]>0 for k in
                ('allocations','permits','bindings','inbound','outbound','from_peer_bytes'))
                and relay['rejected']==relay['overflow']==0,'relay_evidence')
    return len(record['samples'])-verified


def link_check(r, mode):
    if mode in MODES[:3]:
        require('link' not in r and 'pressure' not in r,'unexpected_proxy')
        return {}
    w,p = r['link'],r['pressure']
    require(w['profile']==mode and w['shaped'] is True and w['closed'] is True
            and w['timer']=='credit16-v1' and p['limit']==65536
            and 0 < w['drained'] <= w['written'] <= w['read']==p['readout'] <= p['inbound']
            and p['overflow']==p['invalid']==0,'proxy')
    require(w['pauses']==(0 if mode=='rate_only' else r['duration']//6),'pauses')
    return dict(pauses=w['pauses'],link_bytes=w['drained'],queue_peak=p['high'],
                read_stops=p['stops'],stop_ms=p['stopped_ms'],pending=p['pending'],
                before_shaper_gaps=p['missing'],max_hold_ms=w['longest_hold_ms'])


def summarize(r, plan, *, initial_bps=8000000):
    mode,duration,arm = plan['mode'],int(plan['seconds']),plan['config']
    expected = mode if mode in ('direct','udp') else 'tcp'
    require((r['mode'],r['duration'],r['arm'],r['encoder'])==(mode,duration,arm,'nvenc'),'config')
    require(r['external']==r['errors']==r['scriptErrors']==0 and r['hidden'] is False,'page')
    require(r['release']['closed'] is True and r['release']['checks']==1 and
            number(r['release']['ms']) and r['release']['ms']<=4000,'close')
    tx,rx = r['sender'],r['samples']
    require(len(tx)==len(rx)==duration+1,'sample_count')
    elapsed = rx[-1]['at']-rx[0]['at']
    require(abs(elapsed-duration*1000)<=300 and
            all(500<=b['at']-a['at']<=1500 for a,b in zip(rx,rx[1:])),'timebase')
    uncertain = path_check(r,expected)
    proxy = link_check(r,mode)
    frames = [dict(frame=n,presentation_ms=p,display_ms=t) for n,p,t,*_ in r['frames']]
    display,_ = measure(r['trace'],frames)
    require(display==r['display'],'display')
    for s,t in zip(rx,tx):
        v,a = s['video'],s['audio']
        require((v['codec'],a['codec'],v['frameWidth'],v['frameHeight'])==
                ('video/H264','audio/opus',1080,1920),'track')
        require(t['rate_start']==t['rate_open']==initial_bps and t['rate_errors']==0
                and t['clock_bound']==1 and t['clock_faults']==0,'encoder')
        require(all(count(v[k]) for k in ('framesDecoded','framesDropped','freezeCount','bytesReceived'))
                and number(v['totalFreezesDuration']) and count(a['concealedSamples']),'counter')
    for before,after in zip(rx,rx[1:]):
        for kind,keys in [('video',('framesDecoded','framesDropped','freezeCount','totalFreezesDuration',
                                   'bytesReceived')),('audio',('concealedSamples','totalSamplesReceived'))]:
            require(all(after[kind][k]>=before[kind][k] for k in keys),'reset')
    require(all(a['clock_video_units']<b['clock_video_units'] and a['clock_audio_units']<b['clock_audio_units']
                for a,b in zip(tx,tx[1:])),'send_cadence')
    sliced = sum(s.get('tcp_sliced_frames',0) for s in tx)
    require(sliced>0 if expected=='tcp' and arm=='slice' else sliced==0,'slice')
    require(all(('tcp_sliced_frames' in t)==(arm=='slice') for t in tx),'arm')
    m = r['metrics']
    if 'joined' in r:
        require(metrics(r['joined'],len(frames))==m,'clock')
    else:
        require(m.get('clock_result')=='invalid','clock_missing')
    v,a = rx[-1]['video'],rx[-1]['audio']
    ta,tb = tx[0],tx[-1]
    require(v['framesDecoded']>0 and a['totalSamplesReceived']>0 and
            a['concealedSamples']<=a['totalSamplesReceived'] and
            tb['rate_bytes']>ta['rate_bytes'],'no_media')
    require(tb['clock_video_units']<=len(r['arrivals'])<=tb['clock_video_units']+50,'source_count')
    return dict(route=expected,checking=uncertain,first_ms=r['firstMs'],
                decode_hz=round(1000*(v['framesDecoded']-rx[0]['video']['framesDecoded'])/elapsed,3),
                submit_hz=display['submit_hz'],callback_hz=display['callback_hz'],
                max_gap_ms=display['present_ms_max'],max_callback_ms=display['callback_ms_max'],
                rtp_excess=display['rtp_excess'],dropped=v['framesDropped'],
                freezes=v['freezeCount'],frozen_ms=round(v['totalFreezesDuration']*1000),
                loss_video=v['packetsLost'],loss_audio=a['packetsLost'],
                concealed_ms=round(a['concealedSamples']/48,2),
                concealed_later_ms=round((a['concealedSamples']-rx[0]['audio']['concealedSamples'])/48,2),
                clock=m['clock_result'],clock_coverage=m.get('clock_coverage'),
                clock_abs_p95_ms=m.get('clock_abs_p95_ms'),clock_signed_ms=m.get('clock_signed_ms'),
                video_kbps=round((tb['rate_bytes']-ta['rate_bytes'])*8/elapsed,1),
                rate_low=min(s['rate_current'] for s in tx),sliced=sliced,
                rtt_peak=max((s['rttMs'] for s in rx if number(s['rttMs'])),default=None),
                drained=r['release']['drained'],close_ms=r['release']['ms'],**proxy)


def load_batches(folders, plans):
    # Offline batches may span multiple local sessions. Do not accept
    # substitutions, overlaps, a changed recipe or out-of-order attempts.
    order = [r['slot'] for r in plans]
    known = {r['slot']:r for r in plans}
    evidence, fingerprints = {}, {}
    index = 0
    for folder in folders:
        manifest = json.loads((folder/'plan.json').read_bytes())
        hashes = manifest['files']
        required = set(MEDIA)|{'rtc_lab.py','rtc_lab_receiver.cjs','rtc_lab_turn.py','rtc_transport.py',
                             'encoder50.py','video_policy.py','rtc_trial_link.py','rtc_clock_sender.py',
                             'rtc_display_probe.cjs','rtc_media_clock.cjs','rtc_trial_pressure.py'}
        require(required <= set(hashes) and all(hashes[k]==v for k,v in MEDIA.items()),'material')
        require(all(len(v)==64 and all(c in '0123456789abcdef' for c in v) for v in hashes.values()),'hash')
        token = hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest()
        queue = manifest['plan']
        have = {x.stem for x in folder.glob('*.json') if x.name!='plan.json'}
        require(queue and len(queue)<=len(order)-index,'batch')
        for j,(slot,mode,arm,duration) in enumerate(queue):
            require(slot==order[index+j],'order')
            plan = known[slot]
            require((mode,arm,duration)==(plan['mode'],plan['config'],int(plan['seconds'])),'manifest')
        for slot, *_ in queue:
            if slot not in have:
                break
            have.remove(slot)
            raw = (folder/f'{slot}.json').read_bytes()
            record = json.loads(raw)
            require(slot==record['slot'],'identity')
            evidence[slot] = record
            fingerprints[slot] = token,hashlib.sha256(raw).hexdigest()
            index += 1
        require(not have,'unexpected')
    return evidence,fingerprints


def mark(plan, record, fingerprint, *, reviewer=summarize):
    slot = dict(plan,state='missing')
    if record is None:
        return slot
    slot.update(recipe=fingerprint[0],digest=fingerprint[1])
    result = record['data']
    if record['rc']!=0:
        slot.update(state='failed',reason=result.get('stage','worker'))
        return slot
    try:
        gpu,use,free = record['gpu']
        require('RTX 4090' in gpu and count(use) and use<=25 and count(free) and free>=8192,'hardware')
        require(record['stderr']==0 and number(record['start']) and number(record['elapsed']),'worker')
        slot.update(browser=result['browser'],python=result['python'],aiortc=result['aiortc'],
                    av=result['av'],gpu=gpu,use=use,free=free)
        slot.update(reviewer(result,plan))
        slot.update(state='measured' if slot['clock']=='observed' else 'partial')
    except (KeyError,TypeError,ValueError,IndexError,OverflowError,ZeroDivisionError) as exc:
        slot.update(state='invalid',reason=str(exc)[:48])
    return slot


def group_summary(rows):
    require(len(rows)%4==0,'incomplete_schedule')
    comparisons = []
    for start in range(0,len(rows),4):
        block = rows[start:start+4]
        first = block[0]
        require([r['arm'] for r in block]==list('ABBA') and
                all((r['group'],r['mode'],r['seconds'],r['position'])==
                    (first['group'],first['mode'],first['seconds'],str(i+1)) for i,r in enumerate(block)),'group')
        result = dict(group=first['group'],mode=first['mode'],first=first['slot'],last=block[-1]['slot'])
        valid = all(r['state']=='measured' for r in block)
        aligned = valid and all(len({r[k] for r in block})==1
                                  for k in ('recipe','browser','python','aiortc','av','gpu'))
        result['state'] = 'paired' if aligned else ('different' if valid else 'incomplete')
        if aligned:
            for key in KEYS:
                if all(number(r.get(key)) for r in block):
                    a = median([block[0][key],block[3][key]])
                    b = median([block[1][key],block[2][key]])
                    result.update({f'{key}_A':round(a,4),f'{key}_B':round(b,4),f'{key}_delta':round(b-a,4)})
        comparisons.append(result)
    return comparisons


def write_csv(path, rows):
    columns = list(dict.fromkeys(k for row in rows for k in row))
    with path.open('x',encoding='utf8',newline='') as writer:
        output = csv.DictWriter(writer,columns,lineterminator='\n')
        output.writeheader()
        output.writerows(rows)


def audit(plan_path, folders, dest):
    plans = schedule(plan_path)
    records, keys = load_batches(folders,plans)
    rows = [mark(p,records.get(p['slot']),keys.get(p['slot'])) for p in plans]
    return export_tables(rows,records,dest)


def export_tables(rows,records,dest):
    pairings = group_summary(rows)
    seconds, events = [],[]
    for row in rows:
        if row['state'] not in ('measured','partial'):
            continue
        slot = row['slot']
        data = records[slot]['data']
        for second,(tx,s) in enumerate(zip(data['sender'],data['samples'],strict=True)):
            v,a = s['video'],s['audio']
            seconds.append(dict(slot=slot,second=second,at=s['at'],pair=s['state'],rtt_ms=s['rttMs'],
                video_bytes=v['bytesReceived'],decoded=v['framesDecoded'],dropped=v['framesDropped'],
                video_loss=v['packetsLost'],freezes=v['freezeCount'],frozen_ms=round(v['totalFreezesDuration']*1000),
                audio_loss=a['packetsLost'],concealed=a['concealedSamples'],received=a['totalSamplesReceived'],
                sent_video=tx['clock_video_units'],sent_audio=tx['clock_audio_units'],target=tx['rate_target'],
                current=tx['rate_current'],encoded_bytes=tx['rate_bytes'],sliced=tx.get('tcp_sliced_frames',0),
                video_tx_gap=tx['tx_video_interval_ms'],audio_tx_gap=tx['tx_audio_interval_ms']))
        _,gaps = measure(data['trace'])
        for event in gaps:
            events.append(dict(slot=slot,**event))
    dest.mkdir(exist_ok=False)
    for name,table in [('runs',rows),('pairs',pairings),('seconds',seconds),('events',events)]:
        if table:
            write_csv(dest/(name+'.csv'),table)
    return rows,pairings


if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('locked',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('batches',type=Path,nargs='+')
    args = parser.parse_args()
    slots,pairs = audit(args.locked,args.batches,args.output)
    print(sum(s['state']=='measured' for s in slots),'measured,',
          sum(p['state']=='paired' for p in pairs),'complete comparisons')
