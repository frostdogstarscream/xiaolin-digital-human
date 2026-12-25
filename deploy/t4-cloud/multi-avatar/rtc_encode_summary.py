"""Audit paired pose results without exporting frames, sound or error strings."""
import argparse
import csv
import json
import math
from pathlib import Path
import statistics


AREAS = ('image', 'face', 'mouth')
START = 50


def number(row, key, low, high, integer=False):
    v = row.get(key)
    if (type(v) not in ((int,) if integer else (int, float))
            or not math.isfinite(v) or not low <= v <= high):
        raise ValueError('Missing or invalid measurement: ' + key)
    return v


def samples(data, expected=156, *, fixed_rate=None):
    def target(i):
        return fixed_rate if fixed_rate is not None else (5_000_000 if i < START else 8_000_000)
    return checked_pairs(data, expected=expected, target_for_frame=target)


def checked_pairs(data, *, expected, target_for_frame):
    """Order and common input matter. Do not drop a side or align two unrelated frames."""
    if ('error' in data or 'lines' in data or data.get('frames') != expected or expected <= 100
            or len(data.get('pairs', [])) != 2*expected):
        raise ValueError('Incomplete paired render')
    rows = []
    for n, row in enumerate(data['pairs']):
        i, side = divmod(n, 2)
        if (number(row, 'i', 0, expected-1, True) != i or row.get('arm') != 'AB'[side]):
            raise ValueError('Pair is out of order')
        target = 8_000_000
        if side:
            target = target_for_frame(i)
        if number(row, 'target', 1, 100_000_000, True) != target:
            raise ValueError('Unexpected target')
        item = dict(i=i, arm='AB'[side], target=target,
                    reported=number(row,'reported',1,100_000_000,True),
                    bytes=number(row,'bytes',1,100_000_000,True),
                    idr=number(row,'idr',0,1,True))
        for name in AREAS:
            prefix = name + '_'
            exact = number(row, prefix+'equal', 0, 1, True)
            if exact and (row.get(prefix+'psnr',1) is not None or row.get(prefix+'ssim8') != 1):
                raise ValueError('Inconsistent equality flag')
            item[prefix+'equal'] = exact
            item[prefix+'psnr'] = None if exact else number(row, prefix+'psnr', 0, 150)
            item[prefix+'ssim8'] = number(row, prefix+'ssim8', -1, 1)
        if i:
            for field in ('source_motion','decoded_motion'):
                item[field] = number(row, field, 0, 255)
            if side and item['source_motion'] != rows[-1]['source_motion']:
                raise ValueError('Mismatched motion inputs')
        rows.append(item)
    return rows


def lag(rows):
    """Single stream relative to its own source. This is not a microphone A/V measurement."""
    rows = [r for r in rows if 'source_motion' in r]
    if len(rows) < 10 or statistics.pstdev(r['source_motion'] for r in rows) < .001:
        return None
    errors = {k: statistics.mean(abs(rows[i]['source_motion']-rows[i+k]['decoded_motion'])
                                 for i in range(4,len(rows)-4)) for k in range(-4,5)}
    winners = [k for k,v in errors.items() if math.isclose(v,min(errors.values()),abs_tol=1e-9)]
    return winners[0] if len(winners)==1 else None


def percentile(values, fraction):
    return sorted(values)[math.ceil(len(values)*fraction)-1] if values else None


def describe(values):
    finite = [v for v in values if v is not None]
    return dict(n=len(finite), median=statistics.median(finite) if finite else None,
                p05=percentile(finite,.05), p95=percentile(finite,.95))


def summarize(rows):
    result = {}
    for name, region in (('start', rows[:2*START]), ('rest', rows[2*START:]), ('all', rows)):
        a,b = region[::2],region[1::2]
        summary = dict(n=len(a), changed_sizes=sum(l['bytes']!=r['bytes'] for l,r in zip(a,b)))
        for arm, data in (('A',a),('B',b)):
            summary[arm] = dict(total=sum(r['bytes'] for r in data),
                                idrs=sum(r['idr'] for r in data),
                                reported_mismatch=sum(r['reported']!=r['target'] for r in data),
                                lag_frames=lag(data),
                                motion_mae=statistics.mean(abs(r['source_motion']-r['decoded_motion'])
                                                           for r in data if 'source_motion' in r))
        summary['byte_delta_percent'] = (summary['B']['total']/summary['A']['total']-1)*100
        for area in AREAS:
            for metric in ('psnr','ssim8'):
                field = area+'_'+metric
                diff = [r[field]-l[field] for l,r in zip(a,b)
                        if r[field] is not None and l[field] is not None]
                summary[field] = dict(A=describe([r[field] for r in a]),
                                      B=describe([r[field] for r in b]), delta=describe(diff))
        result[name] = summary
    return result


def export(source, dest):
    rows = samples(json.loads(source.read_bytes()))
    stats = summarize(rows)
    dest.mkdir(parents=True, exist_ok=False)
    with (dest/'paired.csv').open('x',encoding='utf8',newline='') as f:
        writer = csv.DictWriter(f,fieldnames=list(rows[-1]),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    (dest/'quality.json').write_text(json.dumps(stats, indent=2, allow_nan=False)+'\n',encoding='utf8')
    return stats


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('source',type=Path)
    cli.add_argument('dest',type=Path)
    args = cli.parse_args()
    print(json.dumps(export(args.source,args.dest)['start'],allow_nan=False))
