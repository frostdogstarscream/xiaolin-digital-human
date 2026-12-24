"""Only compare paired YUV recordings from the opt-in hardware probe."""
import argparse
import csv
import json
from pathlib import Path
from statistics import median

from rtc_efficiency_probe import PROFILES
from rtc_encode_summary import AREAS, describe, number, samples, summarize


def summarize_profile(data,profile,reverse=False):
    if profile not in PROFILES:
        raise ValueError('Unexpected profile')
    return screen(data,profile,reverse,PROFILES[profile][0])


def screen(data,profile,reverse,rate_kbps):
    """Use identical admission thresholds for all registered experiments."""
    if (data.get('profile')!=profile or type(reverse) is not bool
            or data.get('reverse') is not reverse):
        raise ValueError('Unexpected profile')
    rows=samples(data,fixed_rate=rate_kbps*1000)
    for clean,r in zip(rows,data['pairs'],strict=True):
        clean.update(encode_us=number(r,'encode_us',1,10_000_000,True),
                     nals=number(r,'nals',1,100_000,True),
                     uv_mae=number(r,'uv_mae',0,255),
                     filler=number(r,'filler',0,clean['bytes'],True))
    stats=summarize(rows)
    failures=[]
    for name,region in [('start',rows[:100]),('rest',rows[100:]),('all',rows)]:
        segment=stats[name]
        for arm,items in (('A',region[::2]),('B',region[1::2])):
            segment[arm].update(filler=sum(r['filler'] for r in items),
                                peak=max(r['bytes'] for r in items),
                                uv_mae=describe([r['uv_mae'] for r in items]),
                                encode_us=describe([r['encode_us'] for r in items]))
        segment['uv_delta']=median(y['uv_mae']-x['uv_mae'] for x,y in zip(region[::2],region[1::2]))
        if name=='rest':
            continue
        if segment['byte_delta_percent']>(-10 if name=='all' else -5):
            failures.append(name+'_volume')
        if segment['B']['peak']>1.1*segment['A']['peak']:
            failures.append(name+'_peak')
        if segment['uv_delta']>.025:
            failures.append(name+'_chroma')
        for area in AREAS:
            psnr=segment[area+'_psnr']['delta']
            ssim=segment[area+'_ssim8']['delta']
            if (psnr['n']!=segment['n'] or psnr['median']<-.25 or psnr['p05']<-1.5
                    or ssim['median']<-.00025):
                failures.append(name+'_'+area)
    for arm in 'AB':
        item=stats['all'][arm]
        if item['reported_mismatch'] or item['lag_frames']!=0 or item['encode_us']['p95']>=10000:
            failures.append('timing_or_rate_'+arm)
    if [r['i'] for r in rows[::2] if r['idr']]!=[r['i'] for r in rows[1::2] if r['idr']]:
        failures.append('idr_sequence')
    if not stats['all']['A']['idrs']:
        failures.append('missing_idr')
    return rows,dict(profile=profile,reverse=reverse,measurements=stats,
                     issues=failures,eligible=not failures and profile!='unchanged')


def export(source,dest,profile,reverse=False):
    rows,report=summarize_profile(json.loads(source.read_bytes()),profile,reverse)
    return write(rows,report,dest)


def write(rows,report,dest):
    dest.mkdir(parents=True,exist_ok=False)
    with (dest/'paired.csv').open('x',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[-1]),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    (dest/'quality.json').write_text(json.dumps(report,indent=2,allow_nan=False)+'\n',encoding='utf8')
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('dest',type=Path)
    parser.add_argument('profile',choices=tuple(PROFILES))
    parser.add_argument('--reverse',action='store_true')
    a=parser.parse_args()
    print(export(a.source,a.dest,a.profile,a.reverse)['issues'])
