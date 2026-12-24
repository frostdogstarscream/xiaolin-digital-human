"""Compare the anonymous per-window and per-turn D renderer measurements."""
import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import median


def distribution(values):
    values = sorted(values)
    return dict(n=len(values), median=round(median(values), 3),
                p95=round(values[math.ceil(len(values)*.95)-1], 3), worst=round(values[-1], 3))


def phase(reference, actual, radius=4):
    """Compare frame-to-frame motion of the same patch on the same utterance."""
    if len(reference) != len(actual) or len(actual) <= 2*radius or radius < 1:
        raise ValueError('Missing pose frames')
    if min(max(reference)-min(reference), max(actual)-min(actual)) <= .05:
        raise ValueError('Insufficient lip motion')
    n = len(actual)-2*radius
    errors = {k:sum(abs(reference[i]-actual[i+k]) for i in range(radius,n+radius))/n
              for k in range(-radius,radius+1)}
    return dict(offset=min(errors,key=errors.get), mae=round(errors[0],5))


def compare_motion(rows, reference, candidate):
    sequences = {reference: [], candidate: []}
    for row in rows:
        if row['build'] not in sequences:
            continue
        series = sequences[row['build']]
        value = float(row['delta'])
        if int(row['frame']) != len(series)+2 or not math.isfinite(value) or value < 0:
            raise ValueError('Invalid fixed-pose sequence')
        series.append(value)
    if any(len(series)!=155 for series in sequences.values()):
        raise ValueError('Expected 156 frames of the pinned utterance')
    return phase(sequences[reference], sequences[candidate])


def compare(sessions, turns, reference, candidate):
    if candidate == reference:
        raise ValueError('Distinct builds required')
    windows = {}
    context = set()
    for row in sessions:
        if row['build'] not in (reference,candidate) or row['mode'] != 'ordinary':
            continue
        key = row['run']
        if key in windows or row['status']!='ok' or row['route_ok']!='1':
            raise ValueError('Invalid window '+key)
        if row['size'] != '1080x1920' or row['stable'] != '1' or int(row['speech']) <= 0:
            raise ValueError('Wrong renderer or no speech '+key)
        if int(row['aligned']) != int(row['speech']) or int(row['errors']) or int(row['gaps']):
            raise ValueError('PCM mismatch or speech gap '+key)
        context.add(tuple(row[k] for k in ('model','material','lip','precision','codec','browser','test','entry','port')))
        windows[key]=row
    if len(context)!=1:
        raise ValueError('Mixed or absent test environment')
    samples=defaultdict(list)
    for row in turns:
        if row['run'] in windows:
            samples[row['run']].append(row)
    groups = {}
    for key,window in windows.items():
        data=samples[key]
        if [int(row['turn']) for row in data] != list(range(1,7)):
            raise ValueError('Incomplete six-question window '+key)
        arm = groups.setdefault(window['build'],dict(turns=[],runs=[]))
        arm['turns'].extend(data)
        arm['runs'].append(window)
    if len(groups)!=2 or len(groups[reference]['runs'])!=len(groups[candidate]['runs']):
        raise ValueError('Unbalanced comparison')
    blocks = defaultdict(list)
    for row in windows.values():
        blocks[row['block']].append(row['build'])
    if any(arms != [reference,candidate,candidate,reference] for arms in blocks.values()):
        raise ValueError('Expected a complete A/B/B/A comparison in each block')
    summary = {}
    for arm,group in groups.items():
        runs=group['runs']
        fields=('firstMs','asrMs','modelMs','renderMs','browserMs')
        numbers={f:distribution([int(row[f]) for row in group['turns']]) for f in fields}
        for f in ('decode_fps','display_fps','infer_ms','compose_ms','detail','av_abs_ms','av_p95_ms'):
            values=[float(row[f]) for row in runs]
            if not all(math.isfinite(v) and v>=0 for v in values):
                raise ValueError('Invalid measurement '+f)
            numbers[f]=distribution(values)
            if f in ('decode_fps','display_fps','detail'):
                numbers[f]['worst']=min(values)
        numbers.update({f:sum(int(row[f]) for row in runs)
                        for f in ('aligned','freezes','video_lost','audio_lost','parallel')})
        summary[arm]=numbers
    changes={f:{m:round(100*(summary[candidate][f][m]/summary[reference][f][m]-1),2)
                for m in ('median','p95')} for f in ('firstMs','renderMs')}
    return dict(summary=summary,change_percent=changes,
                review_latency=any(v>5 for change in changes.values() for v in change.values()))


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('reference')
    parser.add_argument('candidate')
    parser.add_argument('--block', action='append', help='Select an A/B/B/A block. Repeat to pool blocks.')
    args=parser.parse_args()
    def read(suffix):
        with (args.folder / ('avatar-engine-render-'+suffix+'.csv')).open(encoding='utf-8-sig',newline='') as f:
            return list(csv.DictReader(f))
    runs = [r for r in read('runs') if not args.block or r['block'] in args.block]
    if args.block and set(args.block) != {r['block'] for r in runs}:
        parser.error('Missing requested comparison block')
    result = compare(runs,read('turns'),args.reference,args.candidate)
    result['fixed_pose'] = compare_motion(read('motion'),args.reference,args.candidate)
    print(json.dumps(result,indent=2))
