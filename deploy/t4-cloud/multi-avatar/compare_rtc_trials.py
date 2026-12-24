"""Summarize matched transport trials. Keep models and media paths separate."""
import argparse
from collections import defaultdict
import csv
import json
import math
from pathlib import Path
from statistics import median


def distribution(values, *, signed=False):
    values = sorted(map(float, values))
    if not values or not all(math.isfinite(v) and (signed or v >= 0) for v in values):
        raise ValueError("Missing or invalid metric")
    return dict(median=round(median(values), 3), p95=values[math.ceil(.95*len(values))-1],
                low=values[0], high=values[-1])


def summarize(runs, turns, reference, candidate, blocks, *, model='plus', mode='ordinary',
              previous_control=False):
    if mode not in ('ordinary','relay','relay_tcp','weak') or model not in ('flash','plus'):
        raise ValueError('Unsupported comparison')
    count = 6 if mode=='ordinary' else 3
    path = {'ordinary':('prflx',''), 'relay':('relay','udp'), 'relay_tcp':('relay','tcp'), 'weak':('relay','tcp')}[mode]
    if reference == candidate or not blocks:
        raise ValueError("Distinct arms and at least one block required")
    if previous_control:
        # A B1 B1 A B2 B2 A shares a single middle A. Only admit the
        # immediately preceding window of this mode, including failed runs.
        if len(blocks)!=1:
            raise ValueError("Only one block can share a previous control")
        windows=[r for r in runs if r['mode']==mode]
        start=next((i for i,r in enumerate(windows) if r['block']==blocks[0]),0)
        if not start or windows[start-1]['arm']!=reference:
            raise ValueError("No adjacent control")
        runs=[dict(windows[start-1],block=blocks[0]),*windows[start:]]
    order = defaultdict(list)
    sites = defaultdict(set)
    context = set()
    groups = defaultdict(list)
    by_run = defaultdict(list)
    seen = set()
    for t in turns:
        by_run[t['run']].append(t)
    for row in runs:
        if row['block'] not in blocks or row['mode'] != mode or row['arm'] not in (reference,candidate):
            continue
        key = row['run']
        if key in seen or row['status'] != 'ok' or row['route_ok'] != '1':
            raise ValueError('Review window '+key)
        seen.add(key)
        if mode=='weak' and (row.get('profile')!='tcp6-stall300-period6'
                             or int(row.get('pauses') or 0)<1 or int(row.get('link_bytes') or 0)<1):
            raise ValueError('Unverified impairment '+key)
        if mode!='weak' and (int(row.get('pauses') or 0) or int(row.get('link_bytes') or 0)):
            raise ValueError('Unexpected link shaping '+key)
        if ((row['width'],row['height'],row['stable']) != ('1080','1920','True')
                or row['released'] != 'True' or int(row['restarts']) or not int(row['windows'])
                or row['model'] != 'qwen-audio-3.1-realtime-'+model
                or (row['ice'],row['relay']) != path or row['protocol']!='udp'):
            raise ValueError('Unexpected stream '+key)
        if (int(row['aligned']) <= 0 or row['speech'] != row['aligned']
                or int(row['gaps']) or int(row['errors'])):
            raise ValueError('Alignment fault '+key)
        if any(int(row[field]) != count for field in ('observed','metered','shape_checks','head_tail')):
            raise ValueError('Incomplete speech observation '+key)
        if [int(t['turn']) for t in by_run[key]] != list(range(1,count+1)):
            raise ValueError('Incomplete turn sequence '+key)
        context.add(tuple(row[k] for k in ('test','entry','port','browser','material','lip','precision','codec')))
        groups[row['arm']].append(row)
        order[row['block']].append(row['arm'])
        sites[row['block']].add(row['site'])
    if any(len(labels)!=1 or '' in labels for labels in sites.values()):
        raise ValueError("Site changed within a comparison block")
    if len(context) != 1 or set(order) != set(blocks):
        raise ValueError("Different environments or missing blocks")
    if any(seq != [reference,candidate,candidate,reference] for seq in order.values()):
        raise ValueError("Incomplete or unordered comparison")
    results = {}
    for arm, windows in groups.items():
        if len({(r['build'],r['pacing'],r['history'],r['playout']) for r in windows}) != 1:
            raise ValueError("Mixed configurations "+arm)
        samples = [t for row in windows for t in by_run[row['run']]]
        summary = dict(n=len(samples),build=windows[0]['build'])
        for field in ('firstMs','asrMs','modelMs','renderMs','browserMs','input_wait_ms',
                      'lookahead_ms','infer_batch_ms','rtc_queue_ms','stop_to_created_ms','created_to_pcm_ms'):
            # WebSocket notices can arrive later than the first RTP audio.
            summary[field] = distribution((t[field] for t in samples),signed=field=='browserMs')
        summary['late_notices'] = sum(float(t['browserMs'])<0 for t in samples)
        for field in ('decode_fps','submit_fps','callback_fps','av_ms','av_p95','detail','mbps',
                      'burst_peak','max_gap_ms'):
            summary[field] = distribution(r[field] for r in windows)
        for field in ('freezes','freeze_ms','video_lost','audio_lost','dropped','nack_requests','missed',
                      'age_512_1023','speech','parallel','seconds','concealed','probe_gaps'):
            summary[field] = sum(int(r[field]) for r in windows)
        if not summary['seconds']:
            raise ValueError('Missing measurement duration')
        summary['concealed_per_second'] = round(summary['concealed']/summary['seconds'],2)
        # A completed question can coincide with a stalled picture or missing
        # audio packets. Keep the individual windows visible alongside medians.
        summary['media_incidents'] = [
            dict(run=r['run'],submit_fps=float(r['submit_fps']),freezes=int(r['freezes']),
                 freeze_ms=int(r['freeze_ms']),video_lost=int(r['video_lost']),
                 audio_lost=int(r['audio_lost']),dropped=int(r['dropped']))
            for r in windows if any(int(r[k]) for k in
                ('freezes','freeze_ms','video_lost','audio_lost','dropped'))]
        results[arm] = summary
    if any(results[reference][field][q] <= 0 for field in ('firstMs','renderMs') for q in ('median','p95')):
        raise ValueError('Non-positive reference duration')
    change = {field:{which:round((results[candidate][field][which]/results[reference][field][which]-1)*100,2)
                     for which in ('median','p95')} for field in ('firstMs','renderMs')}
    return dict(model=model,mode=mode,results=results,percent=change,
                parallel_review=any(r['parallel'] for r in results.values()),
                media_review=bool(results[candidate]['media_incidents']),
                latency_review=any(x>5 for row in change.values() for x in row.values()))


def read(folder, name):
    with (folder / ('avatar-engine-rtc-'+name+'.csv')).open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def observed(runs, turns, reference, candidate, blocks, *, model='plus', mode='ordinary'):
    """Account for failed sessions as well as slow turns in incomplete blocks."""
    summary = {}
    for arm in (reference, candidate):
        windows = [row for row in runs if row['arm']==arm and row['block'] in blocks
                   and row['mode']==mode]
        if any(row['model']!='qwen-audio-3.1-realtime-'+model
               for row in windows if row['status']=='ok'):
            raise ValueError('Mixed models')
        valid = {row['run'] for row in windows if row['status']=='ok'}
        values = [row['firstMs'] for row in turns if row['run'] in valid]
        summary[arm] = dict(attempts=len(windows), completed=len(valid), n=len(values),
                            failed=[row['run'] for row in windows if row['status']!='ok'],
                            firstMs=distribution(values) if values else None)
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('reference')
    parser.add_argument('candidate')
    parser.add_argument('blocks',nargs='+')
    parser.add_argument('--model',choices=['plus','flash'],default='plus')
    parser.add_argument('--mode',choices=['ordinary','relay','relay_tcp','weak'],default='ordinary')
    parser.add_argument('--previous-control',action='store_true',
                        help='Use the adjacent closing control of the preceding block as the opening control.')
    parser.add_argument('--observed',action='store_true',
                        help='Descriptive only. Include incomplete blocks and report failed attempts.')
    args=parser.parse_args()
    if args.observed and args.previous_control:
        parser.error('Overlapping controls are only supported in a matched comparison')
    report = observed if args.observed else summarize
    extra={} if args.observed else dict(previous_control=args.previous_control)
    print(json.dumps(report(read(args.folder,'runs'),read(args.folder,'turns'),
                            args.reference,args.candidate,args.blocks,model=args.model,mode=args.mode,**extra),indent=2))
