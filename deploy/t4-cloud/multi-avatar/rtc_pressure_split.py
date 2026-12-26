"""Post-hoc B4.33 and B4.137 pressure review. No simulation or network calls."""
from collections import Counter
import csv
import hashlib
import io
import json
from pathlib import Path
import statistics

from rtc_lab_audit import path_check,link_check,require
from rtc_notice_audit import reader_stop

SHEETS = {
    '433':'4dabf84ab8ac0843db3f44ed67488c7c037fa6e344c0b23a251fb2c77a4194cd',
    '4137':'713717afd959e9b9a641057486ebce8b2d3d584e827a692a2378283c9bed68c4'
}
MODES = ('tcp','rate_only','stall_only','weak')


def load(root,key):
    raw = (root/('rtc-b'+key+'-loopback')/'runs.csv').read_bytes().replace(b'\r\n',b'\n')
    require(hashlib.sha256(raw).hexdigest()==SHEETS[key],'Unrecognized sheet')
    return list(csv.DictReader(io.StringIO(raw.decode('utf-8'))))


def selection(row):
    if row['state']!='measured':
        return row['state']
    if row['group']=='0':
        return 'pilot'
    if row['mode'] not in MODES:
        return 'other_route'
    if row.get('fault','clean')!='clean':
        return 'additional_faults'
    return 'included'


def record(key,item,r):
    mode = item['mode']
    require(mode==r['mode'] and r['arm']==item['config'] and r['duration']==int(item['seconds']),'Arm')
    require(r['status']=='connected' and r['release']['closed'] is True,'Connection')
    checking = path_check(r,'tcp')
    link_check(r,mode)
    samples = r['samples']
    require(len(samples)==r['duration']+1 and checking==int(item['checking']),'Samples')
    require(2700<=samples[3]['at']-samples[0]['at']<=3300,'Early window')
    require(all(s['video']['codec']=='video/H264' and s['audio']['codec']=='audio/opus'
                and s['video']['frameWidth']==1080 and s['video']['frameHeight']==1920
                for s in samples),'Tracks')
    a = [s['audio']['concealedSamples'] for s in samples]
    v = [s['video']['freezeCount'] for s in samples]
    require(a==sorted(a) and v==sorted(v) and v[-1]==int(item['freezes']),'Counters')
    flags = [s['state']=='in-progress' for s in samples]
    require(sum(flags)==checking,'Candidate flags')
    early = samples[:4]
    rtt = [s['rttMs'] for s in early if s.get('rttMs') is not None]
    stop = dict(first_stop_ms=None,first_queue_bytes=None)
    if mode!='tcp':
        stop.update(reader_stop(r['pressure']))
    return dict(study=key,slot=item['slot'],group=item['group'],mode=mode,arm=item['arm'],
                **stop,early_audio_ms=round((a[3]-a[0])/48,3),
                later_audio_ms=round((a[-1]-a[3])/48,3),peak_early_rtt_ms=max(rtt,default=None),
                early_checks=sum(flags[:4]),all_checks=checking,
                terminal_check=int(flags[-1]),early_freezes=v[3],all_freezes=v[-1],
                video_loss=samples[-1]['video']['packetsLost'],
                audio_loss=samples[-1]['audio']['packetsLost'])


def aggregate(rows):
    for key in SHEETS:
        for mode in MODES:
            if key=='4137' and mode=='stall_only':
                continue
            for arm in 'AB':
                group = [r for r in rows if (r['study'],r['mode'],r['arm'])==(key,mode,arm)]
                require(len(group)==4 and len({r['slot'] for r in group})==4 and
                        sorted(Counter(r['group'] for r in group).values())==[2,2],'Incomplete arm')
                stops = [r['first_stop_ms'] for r in group if r['first_stop_ms'] is not None]
                def med(k):
                    return round(statistics.median(r[k] for r in group),2)
                yield dict(study=key,mode=mode,arm=arm,n=len(group),observed_stops=len(stops),
                           first_stop_min_ms=min(stops,default=None),
                           first_stop_max_ms=max(stops,default=None),
                           early_audio_median_ms=med('early_audio_ms'),
                           later_audio_median_ms=med('later_audio_ms'),
                           early_checks=sum(r['early_checks'] for r in group),
                           checking_runs=sum(r['all_checks']>0 for r in group),
                           checking_samples=sum(r['all_checks'] for r in group),
                           terminal_checks=sum(r['terminal_check'] for r in group),
                           frozen_runs=sum(r['all_freezes']>0 for r in group),
                           freezes=sum(r['all_freezes'] for r in group))


def audit(docs,lab33,lab137):
    rows,inventory = [],[]
    for key,folder in [('433',lab33),('4137',lab137)]:
        for item in load(docs,key):
            raw = (folder/(item['slot']+'.json')).read_bytes()
            require(hashlib.sha256(raw).hexdigest()==item['digest'],'Receipt changed')
            source = json.loads(raw)
            require(source['slot']==item['slot'],'Slot')
            why = selection(item)
            inventory.append(dict(study=key,slot=item['slot'],selection=why))
            if why=='included':
                rows.append(record(key,item,source['data']))
    require(len(inventory)==120 and len(rows)==56,'Coverage')
    return dict(inventory=inventory,positions=rows,summary=list(aggregate(rows)))


def export(docs,lab33,lab137,dest):
    results = audit(docs,lab33,lab137)
    dest.mkdir(exist_ok=False)
    for name,rows in results.items():
        with (dest/(name+'.csv')).open('x',newline='',encoding='utf-8') as f:
            writer = csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n')
            writer.writeheader()
            writer.writerows(rows)


if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ('docs','lab33','lab137','dest'):
        parser.add_argument(k,type=Path)
    export(**vars(parser.parse_args()))
