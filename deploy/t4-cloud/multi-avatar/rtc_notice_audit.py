"""Read-only verification of B4.175 and B4.177 receipts and sanitized comparison tables.

This checks an already finished local trial. No worker or network is started.
"""
import csv
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

import rtc_notice_lab as lab
from rtc_lab_audit import require

PIN = '3c9b9e9d5c2f07584294aa3dc5744c6d44b48b97ab689894aef4d44f0b4529a3'
REPEAT_PIN = '2babaef5215a0fd6a83e82ae147b2bda8598374ba5d92c4acd973b1a5942cca7'


def artifacts(root,recheck=False):
    raw = (root/'kit.zip').read_bytes()
    require(sha256(raw).hexdigest()==(REPEAT_PIN if recheck else PIN),'Bundle')
    with ZipFile(root/'kit.zip') as archive:
        require(sorted(archive.namelist())==sorted(lab.names(recheck)+['pins.json']),'File list')
        pins = json.loads(archive.read('pins.json'))
        require(sorted(pins)==lab.names(recheck) and all(
            sha256(archive.read(k)).hexdigest()==v for k,v in pins.items()),'Files')
    require(json.loads((root/'plan.json').read_bytes())==lab.plan(recheck),'Schedule')
    return pins


def trail(events):
    stages = [(k,-1) for k in ('boot','material','offer','answer','ice')]
    stages += [(k,i) for i in range(15) for k in ('route','media')]
    stages += [(k,14) for k in ('clock','close','released','written')]
    require([(s['stage'],s['sample']) for s in events]==stages,'Stages')
    times = [s['elapsed_ms'] for s in events]
    require(times==sorted(times) and 0<=times[0]<times[-1]<=60000,'Worker clock')


def verify_reads(n):
    # Associate native reports with the actual guard reads. A declined read
    # must not be credited as an accepted sample, or a stale report as fresh.
    trace = n['trace']
    reads = n['reads']
    # The guard takes its origin just inside the page timer. The two
    # independently rounded clocks may put the receipt a millisecond ahead.
    used = good = 0
    previous = None
    for event in trace:
        label,at = event['event'],event['at']
        require(label in ('start','read','extended','reject','expire','restored') and
                event['samples']==good,'Sample index')
        if label=='extended':
            require(good>=3 and 5980<=at<=6250 and at-previous<=621,'Extension')
        if label=='restored':
            require(previous is not None and at-previous<=621,'Freshness')
        if label!='read' and not (label=='reject' and 'cost' in event):
            continue
        require(used<len(reads),'Missing read')
        report = reads[used]
        used += 1
        require(abs(at-event['cost']-report['at'])<=3,'Read start')
        if label=='read':
            require(report['issues']==[] and -1<=at-report['end']<=4 and
                    0<=event['cost']<=181,'Read proof')
            if good:
                require(179<=at-previous<=621 and abs(event['since']-(at-previous))<=1
                        and len(event['delta'])==8 and all(v>0 for v in event['delta']),'Progress')
            else:
                require('delta' not in event and at>=4948,'First read')
            previous = at
            good += 1
        elif event['reason']=='checking':
            require(report['detail']['pair']=='in-progress' and 'pair' in report['issues']
                    and -1<=at-report['end']<=4,'Pair proof')
    require(used==len(reads),'Unused reports')
    return good


def windows(item,r):
    """Per-second flags and guard reads. Deltas bracket, never interpolate."""
    n,rx = r['notice'],r['samples']
    zero = r['frames'][0][5] + n['begin']
    moment = [s['at']-zero for s in rx]
    require(all(t<u for t,u in zip(moment,moment[1:])),'Sample clock')
    points = []
    for i,sample in enumerate(rx):
        if sample['native']['issues']:
            points.append(('second',i,moment[i],sample['native'],i-1,i+1))
    for i,read in enumerate(n['reads']):
        if 'end' not in read:
            continue
        at = read['end']
        j = next((j for j,t in enumerate(moment) if t>at),len(rx))
        points.append(('guard',i,at,read,j-1,j))
    for kind,i,at,obs,a,b in points:
        details = obs['detail']
        ok = 0<=a<b<len(rx)
        def delta(k,v):
            return rx[b][k][v]-rx[a][k][v] if ok else None
        yield dict(slot=item['slot'],kind=kind,index=i,relative_ms=round(at,1),
                   pair=details['pair'],dtls=details['dtls'],nominated=details['nominated'],
                   peer=details['peer'],ice=details['ice'],relay=obs['relay'],
                   conditions=' '.join(obs['issues']),left=a if ok else None,right=b if ok else None,
                   rtt_before_ms=rx[a].get('rttMs') if ok else None,
                   rtt_after_ms=rx[b].get('rttMs') if ok else None,
                   audio_packets=delta('audio','packetsReceived'),
                   video_packets=delta('video','packetsReceived'),
                   decoded=delta('video','framesDecoded'),freezes=delta('video','freezeCount'))


def reader_stop(pressure):
    data = dict(first_stop_ms=None,first_queue_bytes=None)
    prev = count = 0
    for sample in pressure['points']:
        ms,inbound,readout,queued,paused,stops = sample[:6]
        require(ms>=prev and inbound-readout==queued>=0 and paused in (0,1) and
                count<=stops<=count+1,'Reader samples')
        if stops>count:
            require(paused and queued>2*pressure['limit'],'Reader pause')
            if not count:
                data.update(first_stop_ms=ms,first_queue_bytes=queued)
        prev,count = ms,stops
    require(count==pressure['stops'],'Stop count')
    return data


def startup(source):
    """Fixed first three intervals. All four pages must precede the first stall.

    The worker starts before the shaper is constructed. A receipt already back
    inside 5.9s precedes the earliest injected pause, with 100ms to spare.
    Reader time has a separate origin. Do not subtract it from browser times.
    """
    r = source['data']
    times = [s['elapsed_ms'] for s in source['milestones'] if s['stage']=='media']
    require(len(times)==15 and all(a<b for a,b in zip(times,times[1:])),'Sender clock')
    tx,rx = r['sender'],r['samples']
    start = tx[0]['rate_bytes']
    data = dict(slot=source['item']['slot'],mode=r['mode'],cutoff_ms=times[3],
                before_5900=int(times[3]<5900))
    for k in (1,2,3):
        require(tx[k]['rate_bytes']>tx[k-1]['rate_bytes'],'Rate samples')
        data['encoded_kbps_'+str(k)] = round(8*(tx[k]['rate_bytes']-start)/(times[k]-times[0]),1)
    first = rx[0]['audio']['concealedSamples']
    total = rx[3]['audio']['concealedSamples']
    require(0<=first<=total<=rx[-1]['audio']['concealedSamples'],'Audio samples')
    peak = [s['rttMs'] for s in rx[:4] if s.get('rttMs') is not None]
    data.update(initial_audio_ms=round(first/48,2),audio_added_ms=round((total-first)/48,2),
                audio_total_ms=round(total/48,2),peak_rtt_ms=max(peak,default=None),
                checking=sum(s['state']=='in-progress' for s in rx[:4]),
                video_freezes=rx[3]['video']['freezeCount'],video_loss=rx[3]['video']['packetsLost'],
                audio_loss=rx[3]['audio']['packetsLost'],first_stop_ms=None,first_queue_bytes=None)
    if r['mode']=='weak':
        pressure = r['pressure']
        data.update(reader_stop(pressure))
    return data


def verify_probe(item,n):
    policy = item['policy']
    probe = n.get('probe')
    row = dict(probe_result='off' if policy=='A' else 'unused',probe_index=None,
               first_ms=None,again_ms=None,second_ms=None,logical_cost_ms=None,
               first_pair=None,second_pair=None,extra_reads=0,confirmed=0)
    if probe is None:
        return row
    require(policy=='B','Unexpected extra read')
    i = probe['index']
    require(type(i) is int and 0<=i<len(n['reads']),'Recheck index')
    read = n['reads'][i]
    first = probe['first']
    outcome = probe['outcome']
    require(outcome in ('cancel','unconfirmed','changed','stalled','confirmed'),'Outcome')
    require(lab.native(first,'tcp') and first['issues']==['pair'] and
            first['detail']['pair']=='in-progress' and lab.live(first['detail']) and
            read['at']<=first['end']<=read['at']+31,'First report')
    cost = read['end']-read['at']
    row.update(probe_result=outcome,probe_index=i,first_pair=first['detail']['pair'],
               first_ms=first['end'],logical_cost_ms=cost)
    second = probe.get('second')
    if second is None:
        require(outcome=='cancel' and 'again' not in probe,'Missing repeat')
    else:
        again = probe['again']
        require(first['end']+97<=again<=read['at']+156 and
                again<=second['end']<=read['end'],'Repeat time')
        issues = lab.native(second,'tcp')
        row.update(extra_reads=1,again_ms=again,second_ms=second['end'],
                   second_pair=second['detail']['pair'])
        if outcome=='confirmed':
            delta = probe['delta']
            require(not issues and lab.live(second['detail']) and second['end']-read['at']<=180
                    and len(delta)==8 and all(type(x) is int and x>0 for x in delta),'Repeat proof')
            row.update(confirmed=1)
            for k,v in zip(('audio_bytes','audio_packets','video_bytes','video_packets',
                            'decoded','presented','audio_clock','video_clock'),delta):
                row['extra_'+k] = v
    chosen = second if row['confirmed'] else first
    require(all(read[k]==chosen[k] for k in ('detail','issues','relay')),'Selected report')
    if not row['confirmed']:
        require('delta' not in probe,'Credited failure')
    return row


def recheck_groups(rows):
    plan = lab.plan(True)
    require([{k:r.get(k) for k in plan[0]} for r in rows]==plan,'Recheck order')
    for start in range(2,18,4):
        block = rows[start:start+4]
        a,b = [[r for r in block if r['policy']==k] for k in ('A','B')]
        yield dict(series=block[0]['series'],delay=block[0]['delay'],
                   slots=' '.join(r['slot'] for r in block),
                   order=''.join(r['policy'] for r in block),
                   a_retained=sum(r['retained'] for r in a),
                   b_retained=sum(r['retained'] for r in b),
                   a_extended=sum(r['extended'] for r in a),
                   b_extended=sum(r['extended'] for r in b),
                   repeats=sum(r['extra_reads'] for r in b),
                   confirmed=sum(r['confirmed'] for r in b),
                   max_read_ms=max((r['logical_cost_ms'] for r in b
                                    if r['logical_cost_ms'] is not None),default=None),
                   a_checking=sum(r['native_flags'] for r in a),
                   b_checking=sum(r['native_flags'] for r in b),
                   min_submit_hz=min(r['submit_hz'] for r in block),
                   audio_peak_ms=max(r['concealed_ms'] for r in block))


def replay(root,item,pins):
    name = item['slot']
    claim = json.loads((root/(name+'.claim')).read_bytes())
    require(claim['slot']==name and claim['pin']==(REPEAT_PIN if 'policy' in item else PIN),'Receipt ownership')
    raw = (root/(name+'.json')).read_bytes()
    source = json.loads(raw)
    lab.kit.screening(source)
    require(source['files']==pins and source['item']==item and source['rc']==source['stderr']==0,'Receipt')
    gpu,usage,free = source['gpu']
    require('RTX 4090' in gpu and 0<=usage<=25 and free>=8192,'GPU')
    trail(source['milestones'])
    r = source['data']
    row = lab.review(item,r)
    require(r['metrics'].get('clock_voiced',0)==0,'Voice input')
    row.update(valid_reads=verify_reads(r['notice']),
               over120=r['display']['present_over120'],callback_over120=r['display']['callback_over120'],
               bytes_sent=r['sender'][-1]['rate_bytes'],visible_transitions=len(r['notice']['transitions']),
               sha256=sha256(raw).hexdigest())
    if 'policy' in item:
        row.update(verify_probe(item,r['notice']))
    return row,list(windows(item,r)),startup(source)


def groups(rows):
    require([{k:r.get(k) for k in lab.plan()[0]} for r in rows]==lab.plan(),'Incomplete order')
    for s in range(8,40,4):
        block = rows[s:s+4]
        yield dict(series=block[0]['series'],mode=block[0]['mode'],
                   slots=' '.join(r['slot'] for r in block),
                   order=''.join(r['arm'] for r in block),
                   a_requests=sum(1-r['retained'] for r in block if r['arm']=='A'),
                   b_retained=sum(r['retained'] for r in block if r['arm']=='B'),
                   b_extended=sum(r['extended'] for r in block if r['arm']=='B'),
                   b_reasons=' '.join(r['reason'] for r in block if r['reason']),
                   incomplete_seconds=sum(r['native_flags'] for r in block),
                   incomplete_reads=sum(r['read_flags'] for r in block),
                   freezes=sum(r['freezes'] for r in block),
                   frozen_ms=sum(r['frozen_ms'] for r in block),
                   min_submit_hz=min(r['submit_hz'] for r in block),
                   peak_audio_ms=max(r['concealed_ms'] for r in block))


def audit(root,recheck=False):
    pins = artifacts(root,recheck)
    pattern = 'RR*.' if recheck else 'W*.'
    rows,points,early = [],[],[]
    expected = {r['slot'] for r in lab.plan(recheck)}
    for suffix in ('claim','json'):
        require({p.stem for p in root.glob(pattern+suffix)}==expected,'Positions')
    for item in lab.plan(recheck):
        row,w,e = replay(root,item,pins)
        early.append(e)
        rows.append(row)
        points.extend(w)
    return {'positions':rows,'groups':list(recheck_groups(rows) if recheck else groups(rows)),'reports':points,'startup':early}


def export(root,dest,recheck=False):
    tables = audit(root,recheck)
    dest.mkdir(exist_ok=False)
    for name,rows in tables.items():
        keys = list(dict.fromkeys(k for row in rows for k in row))
        with (dest/(name+'.csv')).open('x',newline='',encoding='utf-8') as f:
            writer = csv.DictWriter(f,fieldnames=keys,lineterminator='\n')
            writer.writeheader()
            writer.writerows(rows)


if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('receipts',type=Path)
    parser.add_argument('dest',type=Path)
    parser.add_argument('--recheck',action='store_true')
    args = parser.parse_args()
    export(args.receipts,args.dest,args.recheck)
