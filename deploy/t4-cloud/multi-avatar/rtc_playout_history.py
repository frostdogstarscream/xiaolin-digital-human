"""Descriptive receiver counters. Playback estimates are not audio-content tests."""
import csv
from collections import defaultdict
from pathlib import Path
from statistics import median


def samples(value):
    if value is None or value=='':
        return None
    if type(value) is int and 0<=value<2**53:
        return value
    if (type(value) is str and value.isascii() and value.isdecimal() and
            len(value)<=16 and str(int(value))==value and int(value)<2**53):
        return int(value)
    raise ValueError('Invalid receiver sample count')


def counters(root, runs):
    """Never combine a speech test's before/after diff with the page timer."""
    keyset = {r['run'] for r in runs}
    if len(keyset)!=len(runs):
        raise ValueError('Duplicate run')
    intervals = defaultdict(list)
    path = root/'avatar-engine-rtc-jitter.csv'
    if path.is_file():
        with path.open(encoding='utf-8-sig',newline='') as fp:
            for row in csv.DictReader(fp):
                target = row['run']
                items = intervals[target]
                if target not in keyset or samples(row['sample'])!=len(items)+1 or len(items)>=4100:
                    raise ValueError('Unmatched or unordered receiver sample')
                items.append(samples(row['concealed']))
    out = {}
    for row in runs:
        key = row['run']
        total = samples(row.get('concealed'))
        parts = intervals[key]
        complete = parts and None not in parts
        out[key] = dict(concealed=total,periods=len(parts),
                        period_sum=sum(parts) if complete else None,
                        period_peak=max(parts) if complete else None,
                        period_first=parts[0] if parts else None,
                        period_later=sum(parts[1:]) if complete and len(parts)>1 else None)
    return out


def balanced(runs, blocks, arm):
    group = [r for r in runs if r['block'] in blocks and r['arm']==arm]
    counts = [samples(r.get('concealed')) for r in group]
    if not counts or None in counts or len(counts)!=2*len(blocks):
        return None
    return round(median(counts)/48,2)


def bucket(row):
    if row['ice']=='relay' and row['relay']=='udp':
        return 'turn_udp'
    if row['ice']=='relay' and row['relay']=='tcp':
        return 'turn_tcp_'+row['mode']
    if row['ice'] in ('prflx','srflx','host') and row['protocol']=='udp':
        return 'direct'
    return 'unknown'


def checked(row):
    return row['status']=='ok' and not row['reason'] and row['route_ok']==1 and row['concealed'] is not None


def no_reported_loss(row):
    return checked(row) and all(row[k]==0 for k in ('video_lost','audio_lost','window_vloss','window_aloss'))


def no_reported_freeze(row):
    return all(row[k]==0 for k in ('freezes','freeze_ms','window_freeze_ms'))


def group_stats(key, runs):
    valid = [r for r in runs if checked(r)]
    clear = [r for r in valid if no_reported_loss(r)]
    flagged = [r for r in clear if r['concealed']>=4800]
    return dict(scope=key,attempts=len(runs),complete=len(valid),no_loss=len(clear),
                positive=sum(r['concealed']>0 for r in clear),at_least_4800=len(flagged),
                no_freeze_main=sum(r['freeze_ms']==r['freezes']==0 for r in flagged),
                no_freeze_both=sum(no_reported_freeze(r) for r in flagged),
                median_ms=round(median(r['concealed'] for r in clear)/48,2) if clear else None,
                median_seconds=median(r['seconds'] for r in clear) if clear and
                    all(r['seconds'] is not None for r in clear) else None)


def export(docs, dest):
    from rtc_review import collect, LABELS
    seen = set()
    attempts, tables = [],[]
    for stage in LABELS:
        root = docs/('rtc-b'+stage)
        if not (root/'avatar-engine-rtc-runs.csv').is_file():
            continue
        group = collect(root,stage,seen)['runs']
        attempts.extend(group)
        tables.append(group_stats('B'+stage,group))
    for name in sorted({bucket(r) for r in attempts if checked(r)}):
        tables.append(group_stats(name,[r for r in attempts if bucket(r)==name]))
    tables.insert(0,group_stats('all',attempts))
    fields = ('stage','slot','mode','arm','config','status','reason','protocol','ice','relay','route_ok',
              'seconds','audio_lost','video_lost','window_aloss','window_vloss','freezes','freeze_ms',
              'window_freeze_ms','concealed','periods','period_first','period_later','period_peak','period_sum')
    records = [dict({k:r[k] for k in fields},measured=int(checked(r)),both_loss_zero=int(no_reported_loss(r)),
                    estimated_ms=round(r['concealed']/48,2) if r['concealed'] is not None else None)
               for r in attempts]
    dest.mkdir(exist_ok=False)
    for name,rows in [('summary',tables),('samples',records)]:
        with (dest/(name+'.csv')).open('x',encoding='utf8',newline='') as fp:
            writer = csv.DictWriter(fp,fieldnames=list(rows[0]),lineterminator='\n')
            writer.writeheader()
            writer.writerows(rows)
    return tables


if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('docs',type=Path)
    parser.add_argument('dest',type=Path)
    params = parser.parse_args()
    print(export(params.docs,params.dest)[0])
