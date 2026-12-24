"""Summarize the resource sidecar, not the end-to-end result of a standby run."""
import argparse
import csv
import json
from pathlib import Path
from statistics import median

from rtc_standby_probe import read_samples, SAMPLE_FIELDS, RESOURCE_FIELDS


def stats(rows):
    if not rows:
        raise ValueError('Standby samples required')
    intervals = [b['elapsed_ms']-a['elapsed_ms'] for a,b in zip(rows,rows[1:])]
    active = [r for r in rows if r.get('session_present') and r.get('rtc_connected')]
    idle = [r for r in active if r.get('wake_listening') and r.get('voice_awake')==0]
    summary = dict(samples=len(rows), span_ms=sum(intervals), longest_gap_ms=max(intervals,default=None),
                   connected_samples=len(active), standby_samples=len(idle),
                   error_samples=sum(r.get('render_error')==1 for r in rows),
                   missing_error_status=sum('render_error' not in r for r in rows),
                   max_read_ms=max((r['read_ms'] for r in rows if 'read_ms' in r),default=None))
    summary['standby_span_ms'] = idle[-1]['elapsed_ms']-idle[0]['elapsed_ms'] if idle else None
    observed=[r for r in rows if active and active[0]['elapsed_ms']<=r['elapsed_ms']<=active[-1]['elapsed_ms']]
    summary['disconnected_or_missing_during_session']=len(observed)-len(active)
    summary['mic_stalls']=sum(b['mic_bytes']<=a['mic_bytes'] for a,b in zip(active,active[1:])
                              if 'mic_bytes' in a and 'mic_bytes' in b)
    summary['missing_mic_count']=sum('mic_bytes' not in r for r in active)
    summary['standby_provider_samples']=sum(r.get('provider_connected')==1 for r in idle)
    summary['missing_provider_status']=sum('provider_connected' not in r for r in idle)
    summary['missing_wake_status']=sum('wake_listening' not in r or 'voice_awake' not in r for r in active)
    summary['mic_standby_delta']=None
    if len(idle)>=2 and 'mic_bytes' in idle[0] and 'mic_bytes' in idle[-1]:
        summary['mic_standby_delta']=idle[-1]['mic_bytes']-idle[0]['mic_bytes']
    for k in (*RESOURCE_FIELDS,'audio_queue','model_connects','wake_detections'):
        values=[r[k] for r in rows if k in r]
        entry = dict(missing=len(rows)-len(values),high=max(values,default=None),
                     low=min(values,default=None))
        # Non-overlapping windows. Report no trend on short or incomplete runs.
        if ((summary['standby_span_ms'] or 0) >= 1200000
                and not summary['disconnected_or_missing_during_session']
                and (summary['longest_gap_ms'] or 0)<=45000):
            for part,group in (
                ('early', [r for r in idle if r['elapsed_ms']<idle[0]['elapsed_ms']+600000]),
                ('late', [r for r in idle if r['elapsed_ms']>idle[-1]['elapsed_ms']-600000])):
                observed=[r[k] for r in group if k in r]
                entry[part+'_n']=len(observed)
                entry[part+'_median']=median(observed) if len(observed)>=16 else None
            if entry['early_median'] is not None and entry['late_median'] is not None:
                entry['median_difference']=round(entry['late_median']-entry['early_median'],3)
        summary[k]=entry
    return summary


def export(source, destination):
    rows=read_samples(source)
    summary=stats(rows)
    destination.mkdir(parents=True,exist_ok=False)
    with (destination/'resources.csv').open('x',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=SAMPLE_FIELDS,lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    (destination/'resource-summary.json').write_text(
        json.dumps(summary,indent=2,allow_nan=False)+'\n', encoding='utf8')
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('destination',type=Path)
    args=parser.parse_args()
    print(json.dumps(export(args.source,args.destination)))
