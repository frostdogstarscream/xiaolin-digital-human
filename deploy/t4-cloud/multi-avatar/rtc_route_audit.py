"""Independently check failover observations and keep every non-conforming leg."""
from dataclasses import dataclass
from rtc_lab_audit import count, number, path_check, require, write_csv


@dataclass(frozen=True)
class Leg:
    tier: str
    attempt: int = 0
    block: bool = False
    control: bool = False
    pin: str = ''
    probes: tuple = ()


DROP = (Leg('direct',block=True),Leg('udp',1,block=True))
SCENARIOS = {
    'control':(Leg('direct'),Leg('direct',1,control=True)),
    'restore':(*DROP,Leg('tcp',2,probes=('busy','interrupt','relay','relay')),
               Leg('udp',1,probes=('cooldown','recovered','direct')),Leg('direct',1)),
    'allocation':(*DROP,Leg('tcp',2,probes=('relay','direct','relay','relay')),
                  Leg('udp',1,block=True),Leg('tcp',2,probes=('cooldown',))),
    'binding':(*DROP,Leg('tcp',2,probes=('direct','direct')),Leg('direct',1,block=True),
               Leg('udp',2,block=True),Leg('tcp',3,probes=('cooldown',))),
    'pinned':(Leg('tcp',pin='tcp',probes=('direct','relay')),),
}


ROUTES=('direct','udp','tcp')


def check_votes(entry,items,now):
    require(len(items)==len(entry.probes),'probe_count')
    vote=None
    for pos,(item,label) in enumerate(zip(items,entry.probes)):
        now+=90000 if label=='recovered' else 30000
        inactive=entry.pin or label in ('busy','cooldown')
        direct=label in ('direct','recovered')
        expected=None if inactive else direct
        udp=True if expected is False else None
        if not inactive and pos==len(items)-1:
            vote=0 if direct else 1
        require(item['label']==label and item['at']==now and item['media']==0 and
                item['direct'] is expected and item['udp'] is udp and
                item['vote']==vote and (vote is None or count(item['vote'])),'vote')
        for k,want in [('bindings',expected is True),('allocations',udp is True)]:
            require(count(item[k]) and (item[k]>0)==want,'probe')
    return now,vote


def playback(leg,entry):
    samples=leg['samples']
    connect=leg['connect']
    require(connect['state']=='connected' and count(connect['first']) and
            connect['first']<=connect['elapsed'] and len(samples)==4+len(entry.probes),'samples')
    require(leg['checking']==path_check(leg,entry.tier),'connection')
    rates=leg['rates']
    require(rates['rate_start']==rates['rate_open']==rates['rate_codec']==8_000_000
            and rates['rate_encoded']>0 and rates['rate_bytes']>0 and rates['rate_errors']==0,'encoder')
    for item in samples:
        audio,video=item['audio'],item['video']
        require(item['status']=='connected' and audio['codec']=='audio/opus'
                and video['codec']=='video/H264' and (video['width'],video['height'])==(1080,1920),'tracks')
        require(all(count(item[k][name]) for k in ('audio','video') for name in ('received','bytes','lost'))
                and all(count(video[name]) for name in ('decoded','dropped','frozen'))
                and count(audio['concealed']) and count(item['at']) and count(item['frames']),'counter')
    def growing(fn,strict=False):
        numbers=list(map(fn,samples))
        return numbers==sorted(numbers) and (not strict or numbers[-1]>numbers[0])
    require(growing(lambda x:x['frames'],True) and growing(lambda x:x['at'],True) and
            growing(lambda x:x['video']['decoded'],True) and
            all(growing(lambda x:x[m][k],True) for m in ('audio','video') for k in ('received','bytes')) and
            growing(lambda x:x['audio']['concealed']) and
            all(growing(lambda x:x['video'][k]) for k in ('frozen','dropped')),'stalled')
    start,end=samples[0],samples[-1]
    ms=end['at']-start['at']
    require(ms>=2900,'duration')
    return dict(first=connect['first'],span=ms,frames=end['frames']-start['frames'],
                fps=round(1000*(end['frames']-start['frames'])/ms,3),
                decoded=end['video']['decoded'],audio_packets=end['audio']['received'],
                audio_loss=end['audio']['lost'],video_loss=end['video']['lost'],
                freezes=end['video']['frozen'],dropped=end['video']['dropped'],
                concealed=end['audio']['concealed'],
                later=end['audio']['concealed']-start['audio']['concealed'])


def blockage(leg,entry):
    connect=leg['connect']
    require(not any(k in leg for k in ('samples','rates','route','probes'))
            and connect['state'] in ('connecting','failed','new','disconnected') and connect['first'] is None
            and (connect['state']=='failed' or connect['elapsed']>=5500)
            and count(leg['sink']['attempts']) and leg['sink']['attempts']>0,'injection')
    if entry.tier=='direct':
        require('turn' not in leg,'unexpected_turn')
    else:
        relay=leg['turn']
        require(all(count(relay[k]) and relay[k]>0 for k in ('allocations','permits','inbound'))
                and not any(relay[k] for k in ('outbound','from_peer_bytes','rejected','overflow')),'sink')
    return dict(blocked_ms=connect['elapsed'],discarded_checks=leg['sink']['attempts'])


def check(data,name):
    require(name in SCENARIOS,'case')
    return validate_media(data,name,SCENARIOS[name],check_votes)


def validate_media(data,name,entries,check_probe):
    require(data['scenario']==name and data['full'] is True and 'error' not in data
            and data['released'] is True and data['external']==data['scriptErrors']==0,'execution')
    require(len(data['legs'])==len(entries),'legs')
    rows,probes=[],[]
    planned,now=None,0
    for index,(leg,entry) in enumerate(zip(data['legs'],entries),1):
        tier=ROUTES.index(entry.tier)
        require(leg['stage']=='done' and leg['expected']==entry.tier and
                count(leg['attempt']) and leg['attempt']==entry.attempt and leg['blocked'] is entry.block
                and count(leg['tier']) and leg['tier']==tier and leg['relay'] is (tier>0)
                and leg['planned']==planned and (planned is None or count(leg['planned']) and tier==planned)
                and leg['policy']==('relay' if tier else 'all') and leg['spare']==0,'selection')
        release=leg['release']
        require(leg['client_closed'] is True and release['closed'] is True and release['checks']==1
                and number(release['ms']) and 0<=release['ms']<4000 and count(leg['elapsed'])
                and count(leg['connect']['elapsed']) and leg['elapsed']>=leg['connect']['elapsed'],'close')
        planned=None
        if entry.block:
            details=blockage(leg,entry)
        else:
            require('sink' not in leg,'unexpected_sink')
            details=playback(leg,entry)
            now,planned=check_probe(entry,leg['probes'],now)
            probes.extend(dict(leg=index,**v) for v in leg['probes'])
        rows.append(dict(leg=index,route=entry.tier,attempt=entry.attempt,blocked=int(entry.block),
                         planned=leg['planned'],next_tier=planned,elapsed=leg['elapsed'],close=release['ms'],
                         **details))
    require(planned is None,'unfinished')
    return rows,probes


def schedule():
    order=('control','restore','allocation','binding','pinned')
    return [dict(slot=f'R{n:02}',case=name) for n,name in enumerate(order+order[::-1],1)]


def export(rows,dest):
    runs,legs,probes=[],[],[]
    for plan,packet in rows:
        slot,name=plan['slot'],plan['case']
        row=dict(plan,state='missing')
        runs.append(row)
        if packet is None:
            continue
        data=packet['data']
        row.update(digest=packet['digest'],start=packet['start'],seconds=packet['elapsed'])
        if packet['rc'] or 'error' in data:
            row.update(state='failed',stage=(data.get('legs') or [{}])[-1].get('stage','boot'))
            continue
        try:
            gpu,use,free=packet['gpu']
            require('RTX 4090' in gpu and count(use) and use<=25 and count(free) and free>=8192,'hardware')
            require(packet['stderr']==0 and number(packet['start']) and number(packet['elapsed']),'worker')
            row.update(gpu=gpu,use=use,free=free,**{k:data[k] for k in ('browser','python','aiortc','av','aioice')})
            items,votes=check(data,name)
        except (ValueError,TypeError,KeyError,IndexError,OverflowError) as exc:
            row.update(state='invalid',stage=str(exc)[:36])
            continue
        legs.extend(dict(slot=slot,case=name,**leg) for leg in items)
        probes.extend(dict(slot=slot,case=name,**v) for v in votes)
        row.update(state='measured',legs=len(items),probes=len(votes),blocked=sum(i['blocked'] for i in items),
                   switches=sum(p['vote'] is not None for p in votes),
                   wait=sum(i.get('blocked_ms',0) for i in items if i['leg']>2))
    dest.mkdir(exist_ok=False)
    for key,table in [('runs',runs),('sessions',legs),('probes',probes)]:
        if table:
            write_csv(dest/f'{key}.csv',table)
    return runs,legs,probes


def audit(lock,folders,dest):
    return export(read_batches(lock,folders,schedule()),dest)


def read_batches(lock,folders,expected,extra=()):
    import csv
    import json
    import hashlib
    from rtc_lab_audit import MEDIA
    with lock.open(encoding='utf8',newline='') as f:
        plans=list(csv.DictReader(f))
    require(plans==expected,'schedule')
    required={'rtc_route_lab.cjs','rtc_route_lab.py','rtc_route_audit.py','rtc_transport.js',
              'rtc_lab.py','rtc_lab_receiver.cjs','rtc_lab_turn.py','rtc_transport.py',
              'rtc_clock_sender.py','rtc_lab_audit.py','encoder50.py','video_policy.py'}
    required.update(extra)
    files=None
    collected=[]
    for folder in folders:
        manifest=json.loads((folder/'plan.json').read_bytes())
        if files is None:
            files=manifest['files']
            require(required<=set(files) and all(files.get(k)==v for k,v in MEDIA.items()),'material')
            require(all(len(v)==64 and all(c in '0123456789abcdef' for c in v) for v in files.values()),'hash')
        require(files==manifest['files'] and manifest['plan']==plans[len(collected):],'change')
        have={x.stem for x in folder.glob('*.json') if x.name!='plan.json'}
        for p in manifest['plan']:
            slot=p['slot']
            if slot not in have:
                break
            have.remove(slot)
            raw=(folder/f'{slot}.json').read_bytes()
            packet=json.loads(raw)
            require(packet['slot']==slot and packet['data']['scenario']==p['case']
                    and packet['data'].get('arm')==p.get('arm'),'identity')
            packet['digest']=hashlib.sha256(raw).hexdigest()
            collected.append(packet)
        require(not have,'order')
    return list(zip(plans,collected+[None]*(len(plans)-len(collected))))


if __name__=='__main__':
    import argparse
    from pathlib import Path
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('lock',type=Path)
    parser.add_argument('dest',type=Path)
    parser.add_argument('folders',type=Path,nargs='+')
    args=parser.parse_args()
    result=audit(args.lock,args.folders,args.dest)
    print(sum(r['state']=='measured' for r in result[0]),'measured')
