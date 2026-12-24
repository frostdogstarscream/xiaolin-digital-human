"""Compare 4090 network interface deltas with survivor-independent server media windows."""
import argparse
import bisect
import csv
import gzip
import json
from pathlib import Path
from statistics import median
from rtc_nic_probe import clock_interval, deltas


def join(rows,media,clock):
    # Diagnostic nearest end time only. No partial packet attribution.
    if clock['uncertainty_ms']>200:
        return []
    stamps=[r['receiver_ms']+clock['offset_ms'] for r in rows]
    joined=[]
    for window in media:
        end=window.get('time_ms')
        if type(end) is not int or not 500<=(window.get('window_ms') or 0)<=1800 or not stamps:
            continue
        idx=bisect.bisect_left(stamps,end)
        choices=[i for i in (idx-1,idx) if 0<=i<len(stamps)]
        best=min(choices,key=lambda i:abs(stamps[i]-end))
        diff=stamps[best]-end
        if abs(diff)>550:
            continue
        sample=rows[best]
        info=dict(window=window['window'],end_ms=end,sample_error_ms=diff,
                  rx_kbps=round(sample['bytes_recv']*8/sample['dt_ms'],1),
                  tx_kbps=round(sample['bytes_sent']*8/sample['dt_ms'],1),
                  **{k:window.get(k) for k in ('freezeCount','freeze_ms','audio_lost','video_lost',
                       'receive_gap_ms','send_gap_ms','video_kbps','audio_kbps')})
        info['burst']=int((info['video_lost'] or 0)>=100 or (info['audio_lost'] or 0)>=5)
        joined.append(info)
    return joined


def summarize(dataset,media):
    clock=clock_interval(dataset['clock'])
    rows=deltas(dataset['samples'])
    joined=join(rows,media,clock)
    result=dict(clock=clock,receiver_samples=len(dataset['samples']),receiver_intervals=len(rows),
                paired_windows=len(joined),media_windows=len(media),**{
                k:sum(r[k] for r in rows) if rows else None for k in ('errin','errout','dropin','dropout')})
    for flag,name in [(0,'other'),(1,'burst')]:
        group=[r for r in joined if r['burst']==flag]
        result[name]=dict(n=len(group),**{k:median(r[k] for r in group) if group else None
                                         for k in ('rx_kbps','tx_kbps')})
    return result,rows,joined


def export(source,trial,slot,destination):
    with (trial/'avatar-engine-rtc-runs.csv').open(encoding='utf8') as f:
        matches=[r for r in csv.DictReader(f) if r['slot']==slot]
    if len(matches)!=1:
        raise ValueError('Need exactly one trial')
    run=matches[0]
    data=json.loads(source.read_bytes())
    if (run['route_before']!='12' or run['route_after']!='12' or run['run']!=data['run']
            or run['parallel']!='0' or run['route_ok']!='1' or run['protocol']!='udp' or run['relay']):
        raise ValueError('Cannot establish a matching direct trial')
    with gzip.open(trial/'media.jsonl.gz') as f:
        media=[r for r in map(json.loads,f) if r['run']==run['run']]
    report,rows,joined=summarize(data,media)
    destination.mkdir(parents=True,exist_ok=False)
    (destination/'nic-summary.json').write_text(json.dumps(report,indent=2,allow_nan=False)+'\n',encoding='utf8')
    for key,values in (('nic',rows),('nearest',joined)):
        if values:
            with (destination/(key+'.csv')).open('x',encoding='utf8',newline='') as f:
                writer=csv.DictWriter(f,fieldnames=list(values[0]),lineterminator='\n')
                writer.writeheader()
                writer.writerows(values)
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('trial',type=Path)
    parser.add_argument('slot')
    parser.add_argument('destination',type=Path)
    args=parser.parse_args()
    print(json.dumps(export(args.source,args.trial,args.slot,args.destination),allow_nan=False))
