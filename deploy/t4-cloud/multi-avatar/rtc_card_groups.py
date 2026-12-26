"""Recompute both pilot decisions and position-balanced end-to-end card groups."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from statistics import median

import rtc_card_audit as audit
from rtc_standby_audit import require


MANIFEST = 'bf5993f6c9df4191baffcfa945b9484b7c7565c1afb7efbbff708e6ec313ba94'
BASE = ('slot', 'phase', 'group', 'position', 'route', 'arm')
TOTALS = ('intact_heads','intact_tails','fragments','unmatched','video_freezeCount','video_freezeMs',
          'video_framesDropped','video_packetsLost','audio_packetsLost','audio_concealedSamples',
          'audio_silentConcealedSamples','stall_count','stall_ms','video_bytesReceived','video_framesDecoded')
MEDIANS = ('window_fps','callback_fps','gap_p95_ms','max_gap_ms','tap_drift_ms',
           'first_offset_ms','end_change_ms','enqueue_us')
PUBLIC = BASE + ('gate','issue','eligible','duration_ms','callbacks','missed_callbacks','presented',
                 'tap_reads','tap_span_ms','tap_interval_max_ms','false_match','matched_heads','matched_tails',
                 'audio_bytesReceived','audio_totalSamplesReceived',
                 'gateway_samples','model_attempts','external_tcp','turn_tcp_attempts','forward_errors',
                 'longest_miss') + TOTALS + MEDIANS


def origin(path, label):
    return json.loads((path/(label+'.json')).read_bytes())


def verified(source):
    data = (source/'pinned.json').read_bytes()
    require(hashlib.sha256(data).hexdigest()==MANIFEST, 'pin')
    pins = json.loads(data)
    require(pins['plan']==audit.PLAN, 'plan')
    for ref, name in (('driver','run.py'),('harness','observe.cjs')):
        require(hashlib.sha256((source/name).read_bytes()).hexdigest()==pins[ref], 'bundle')
    return pins


def offsets(items):
    # Each item includes the displacement from the known signal timeline in
    # samples. Require all four positions at BOTH ends for a change estimate.
    require(len(items)==300 and all(w['cycle']==i//50+1 for i,w in enumerate(items)), 'positions')
    start = [w['shift_16k'] for w in items[:4]]
    end = [w['shift_16k'] for w in items[-4:]]
    if None in start:
        return None,None
    initial=median(start)/16
    return initial, None if None in end else median(end)/16-initial


def inspect(source, item, pins):
    path = source/item['slot']
    result = {k:item[k] for k in BASE}
    if not path.exists():
        return dict(result,gate='missing',eligible=0), [], []
    row, cycles, windows = audit.read(path,item)
    if row['gate']!='measured':
        return dict(result,gate='review',issue=row['issue'],eligible=0), [], []
    try:
        ident, nic = origin(path,'id'), origin(path,'nic')
        arm = item['arm']
        require(ident['mode']=='offline-card' and ident['turn_mode']=='media-only-v2'
                and ident['driver']==pins['driver'] and ident['remote']==pins['remote'][arm]
                and ident['fixture']==pins['fixtures'][arm] and nic['edge']==pins['edge'], 'origin')
        require(origin(path,'line')==row, 'line')
        browser = origin(path,'browser')
        for point in [browser['initial'],browser['report']]:
            require(point['serverMatch'] is True and
                    (item['route']=='direct' or point['turnMatch'] is True), 'endpoint')
        first, change = offsets(windows)
        row.update(eligible=int(audit.sufficient(row)),first_offset_ms=first,end_change_ms=change,
                   longest_miss=max(q['missing_run'] for q in cycles),
                   forward_errors=origin(path,'forward')['io_failed'])
        require(row['fragments']+row['unmatched']==300 and row['false_match']==0 and
                sum(r['matched'] for r in cycles)==row['fragments'], 'coverage')
    except (KeyError, TypeError, IndexError, OSError, ValueError, ArithmeticError) as error:
        safe=('origin','line','endpoint','coverage','positions')
        return dict(result,gate='review',issue=str(error) if str(error) in safe else 'incomplete',eligible=0), [], []
    return ({k:v for k,v in row.items() if k in PUBLIC},
            [dict(slot=item['slot'],**q) for q in cycles],
            [dict(slot=item['slot'],**q) for q in windows])


def intervals(slot, browser, row):
    """Trace browser presentation callbacks. Arrival times need not be monotonic."""
    start, stop = browser['windowMs']['start'], browser['windowMs']['end']
    frames = [f for f in browser['report']['frames'] if start <= f[1] <= stop]
    require(len(frames)==row['callbacks'], 'callbacks')
    spans=[]
    for a,b in zip(frames,frames[1:]):
        for f in (a,b):
            require(all(x is None or type(x) is int and 0<=x<=2**53-1 for x in f[2:]), 'metadata')
        dt=b[1]-a[1]
        present_delta=b[0]-a[0]
        received=None if a[2] is None or b[2] is None else b[2]-a[2]
        spans.append(dict(slot=slot,at_ms=a[1]-start,delta_ms=dt,presented=present_delta,
                          long_gap=int(dt>=170),receive_step_ms=received,
                          prior_receive_to_present_ms=None if a[2] is None else a[1]-a[2],
                          receive_to_present_ms=None if b[2] is None else b[1]-b[2],
                          processing_ms=b[3],display_lead_ms=None if b[4] is None else b[4]-b[1]))
    require(sum(t['presented'] for t in spans)==row['presented'] and
            sum(t['delta_ms'] for t in spans)==row['duration_ms'] and
            max(t['delta_ms'] for t in spans)==row['max_gap_ms'] and
            sum(t['long_gap'] for t in spans)==row['stall_count'] and
            sum(t['delta_ms'] for t in spans if t['long_gap'])==row['stall_ms'], 'timeline')
    return spans


def compare(rows):
    require(len(rows)==4 and len({r['slot'] for r in rows})==4 and
            len({(r['group'],r['route']) for r in rows})==1 and all(r['phase']==rows[0]['phase'] for r in rows)
            and [r['position'] for r in rows]==list('1234'), 'block')
    order=''.join(r['arm'] for r in rows)
    require(order=={'forward':'ABBA','reverse':'BAAB'}.get(rows[0]['phase']), 'order')
    missing=[r['slot'] for r in rows if r['gate']!='measured' or not r['eligible']]
    line=dict(group=rows[0]['group'],route=rows[0]['route'],order=order,
              complete=int(not missing),excluded=' '.join(missing))
    if missing:
        return line
    for arm in 'AB':
        pair=[r for r in rows if r['arm']==arm]
        for name in TOTALS:
            line[arm+'_'+name]=sum(r[name] for r in pair)
        for name in MEDIANS:
            a,b=[r[name] for r in pair]
            if a is not None and b is not None:
                line[arm+'_'+name]=median([a,b])
        # The counter snapshots surround, but do not exactly share, the
        # presentation window. Avoid inferring a bitrate or encoder QP from it.
        frames=line[arm+'_video_framesDecoded']
        require(frames>0, 'frames')
        line[arm+'_video_bytes_per_decoded']=round(line[arm+'_video_bytesReceived']/frames,6)
        # 48 kHz Opus. Keep this separate from native browser video freezes.
        line[arm+'_audio_concealed_ms']=round(line[arm+'_audio_concealedSamples']/48,6)
        line[arm+'_peak_gap_ms']=max(r['max_gap_ms'] for r in pair)
    for k in TOTALS+MEDIANS+('video_bytes_per_decoded','audio_concealed_ms','peak_gap_ms'):
        if 'A_'+k in line and 'B_'+k in line:
            line['delta_'+k]=round(line['B_'+k]-line['A_'+k],6)
    return line


def export(source, plan, dest):
    items=audit.schedule(plan)
    pins=verified(source)
    require({p.name for p in source.glob('Y*') if p.is_dir()}<={r['slot'] for r in items}, 'unknown')
    runs,parts,fragments,spans=[],[],[],[]
    for item in items:
        row, phrases, windows=inspect(source,item,pins)
        runs.append(row)
        parts.extend(phrases)
        fragments.extend(windows)
        if row['gate']=='measured':
            spans.extend(intervals(row['slot'],origin(source/row['slot'],'browser'),row))
    require(all(r['phase']=='pilot' for r in runs[:6]) and
            (all(r['gate']=='missing' for r in runs[6:]) or all(r['eligible'] for r in runs[:6])), 'pilot')
    blocks=[compare(runs[n:n+4]) for n in range(6,30,4)]
    dest.mkdir(exist_ok=False,parents=True)
    for name, records in (('runs',runs),('phrases',parts),('fragments',fragments),('groups',blocks),
                          ('long-gaps',[r for r in spans if r['long_gap']])):
        if records:
            keys=PUBLIC if name=='runs' else list(dict.fromkeys(k for r in records for k in r))
            with (dest/(name+'.csv')).open('x',encoding='utf8',newline='') as handle:
                writer=csv.DictWriter(handle,fieldnames=keys,lineterminator='\n')
                writer.writeheader()
                writer.writerows(records)
    return runs,blocks


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for field in ('source','plan','destination'):
        parser.add_argument(field,type=Path)
    args=parser.parse_args()
    runs,blocks=export(args.source,args.plan,args.destination)
    print('measured',sum(r['gate']=='measured' for r in runs),'eligible',sum(r['eligible'] for r in runs),
          'complete',sum(b['complete'] for b in blocks))
