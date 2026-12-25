"""Prepare or run fixed, offline WebRTC series. No deployment/remote transport."""
import argparse
import csv
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile,ZIP_DEFLATED

HERE=Path(__file__).resolve().parent
MEDIA={'card.mp4':'a307863b3e361d1cfcdfbe5ef378806c682cd3db922fb8b295a20c084a027c05',
       'year.pcm':'e225caad1e191c604f15eeee6508c549d7dcf116ee9466e8859c1fbb7c624fba'}
LABEL={'U':444,'Q':445,'V':446,'H':447,'N':452,'S':453,'Z':455}
DIRECT={'H','N','S','Z'}
PAUSE_SERIES=DIRECT|{'U'}
# Read-only compatibility for the exact earlier source manifests. New runs
# always require all current worker digests, including on resume.
PRIOR_N={'U':'1ee842907c68729c7f76996e82563ba02fa9c2c1d78a3d2923ea2d46c4b6bbaa',
         'Q':'51f50467ffeae43ea7449d4dbf16dedba30ab1904058eee08f3e581135202f12',
         'V':'51f50467ffeae43ea7449d4dbf16dedba30ab1904058eee08f3e581135202f12',
         'H':'6df4f987e559d0e2c8e2fa5f15bb6af4245189314aea740ab08de33f9b6867e7',
         'N':'4418a664f2999f3d369fbce9ad6e63bfa43c63ee67392c428b8b5659a3e73b15'}
PRIOR_H={'U':'2039cb16f8bea7c16d03acf999b2c4687441eae84a2cd4efe6bbe8598c398a74',
         'Q':'aac4fcbf37c46efd4f9697851ee9887a8bef8597f878648d95525a642f1c2853',
         'H':'fc683992a0026c21ff87802ae08fafc4ef1ef3784a36d55bc1cf9f3f69b3dc6b',
         'V':'aac4fcbf37c46efd4f9697851ee9887a8bef8597f878648d95525a642f1c2853'}
LEGACY={'U':'93d8436b70ec78f76fd280ad54f7b6cf597d5ff9a98581cef35f5ed651da6287',
        'Q':'d1fe93f97b1a1364b9f16213a50e7254e5d886d6d2823823c52f05f3f5e0c523',
        'V':'d1fe93f97b1a1364b9f16213a50e7254e5d886d6d2823823c52f05f3f5e0c523'}
BASE=set("""rtc_lab.py rtc_lab_receiver.cjs rtc_lab_turn.py rtc_clock_sender.py rtc_display_audit.py
  rtc_display_probe.cjs rtc_media_clock.py rtc_media_clock.cjs rtc_voice_experiment.py
  rtc_trial_link.py rtc_trial_dataset.py rtc_trial_pressure.py rtc_trial_sequences.py
  rtc_trial_trace.py rtc_trial_voice.py rtc_pressure_summary.py rtc_lab_audit.py
  rtc_transport.py rtc_transport.js video_policy.py encoder50.py""".split())|set(MEDIA)
GAPS=set("""rtc_gap_shape.py rtc_gap_client.cjs rtc_gap_pattern.py rtc_lab_playout.py
  rtc_gap_audit.py performance_monitor.js""".split())
RELAY=set("""rtc_route_lab.py rtc_route_lab.cjs rtc_route_audit.py rtc_path_lab.py
  rtc_path_lab.cjs rtc_path_audit.py rtc_pulse_lab.py rtc_pulse_lab.cjs
  rtc_pulse_audit.py rtc_loop_worker.py rtc_queue_meter.py rtc_queue_audit.py
  rtc_path_proof.js rtc_path_proof.py""".split())
GATEWAY={'rtc_transport.py','rtc_transport.js','video_policy.py','performance_monitor.js',
         'rtc_path_proof.js','rtc_path_proof.py'}


def check(ok,reason):
    if not ok:
        raise ValueError(reason)


def names(key):
    check(key in LABEL,'unknown series')
    if key=='Z':
        return names('H')|{'rtc_gap_balance.py'}
    if key=='S':
        return names('H')|{'rtc_meter_lab.cjs','rtc_meter_audit.py'}
    if key=='N':
        return names('H')|{'rtc_settle_audit.py'}
    if key=='H':
        return BASE|GAPS|{'rtc_direct_hold.py'}
    return BASE|(GAPS if key=='U' else RELAY)


def lock(key):
    return f'avatar-engine-rtc-b{LABEL[key]}-locked.csv'


def orders(key):
    if key=='Z':
        import rtc_gap_balance
        return rtc_gap_balance.schedule()
    if key=='S':
        import rtc_meter_audit
        return rtc_meter_audit.schedule()
    if key in ('U','H','N'):
        import rtc_gap_audit
        if key=='N':
            return rtc_gap_audit.settle_schedule()
        return rtc_gap_audit.direct_schedule() if key=='H' else rtc_gap_audit.schedule()
    import rtc_queue_audit
    return rtc_queue_audit.schedule(retest=key=='V')


def fingerprint(path):
    return sha256(path.read_bytes()).hexdigest()


def verify_lock(root,key):
    plan=orders(key)
    with (root/lock(key)).open(encoding='utf8',newline='')as f:
        check(list(csv.DictReader(f))==plan,'registered order changed')
    return plan


def package(card,clip,dest):
    # The allowlist excludes configs, browser state, credentials and role data.
    source=HERE.parents[2]
    gateway=source/'avatar-2d/experiments/qwen-realtime-v2'
    paths={'card.mp4':card,'year.pcm':clip,Path(__file__).name:Path(__file__),
           'encoder50.py':gateway.parent/'presenter-50fps/encoder50.py',
           'README.txt':HERE/'rtc_lab_series.txt'}
    for f,digest in MEDIA.items():
        check(fingerprint(paths[f])==digest,'unregistered calibration media')
    keys=[k for k in LABEL if (source/'docs'/lock(k)).is_file()]
    check('Q' in keys and 'U' in keys,'missing registrations')
    for k in keys:
        verify_lock(source/'docs',k)
        paths[lock(k)]=source/'docs'/lock(k)
        for name in names(k):
            paths.setdefault(name,(gateway if name in GATEWAY else HERE)/name)
    meta=dict(series=keys,files={k:fingerprint(p) for k,p in paths.items()})
    with ZipFile(dest,'x',ZIP_DEFLATED,compresslevel=6)as archive:
        for name,p in sorted(paths.items()):
            archive.write(p,name)
        archive.writestr('manifest.json',json.dumps(meta,indent=2,sort_keys=True))
    with ZipFile(dest)as archive:
        check(not archive.testzip() and set(archive.namelist())==set(paths)|{'manifest.json'},'zip')
        for name,digest in meta['files'].items():
            check(sha256(archive.read(name)).hexdigest()==digest,'packed file changed')
    return meta


def prepare(key,root=HERE):
    meta=json.loads((root/'manifest.json').read_bytes())
    series=meta['series']
    # Keep earlier kits in registration order. Every generation starts with U and Q.
    check(isinstance(series,list) and len(series)>=2 and
          series==list(LABEL)[:len(series)] and key in series,'registration')
    expected={'README.txt','rtc_lab_series.py'}|{lock(s)for s in series}
    for s in series:
        expected.update(names(s))
    check(set(meta['files'])==expected,'unexpected manifest')
    for name in expected:
        f=root/name
        check(not f.is_symlink() and f.is_file() and fingerprint(f)==meta['files'][name],'file changed '+name)
    check(all(meta['files'][k]==v for k,v in MEDIA.items()),'media')
    return verify_lock(root,key),{k:meta['files'][k]for k in sorted(names(key))}


def wire(plan,key):
    if key in PAUSE_SERIES:
        return [[e['slot'],e['mode'],e['arm'],int(e['seconds'])]for e in plan]
    return plan


def command(key,item):
    args=[sys.executable,'-B','-X','utf8']
    if key in PAUSE_SERIES:
        route='udp' if key=='U' else 'direct'
        job=args+['rtc_lab.py','year.pcm',route,'smooth','--duration',item['seconds'],
                  '--card','card.mp4','--gap',item['mode'],'--condition',item['arm']]
        if key in DIRECT:
            job+=['--offset',item['offset_ms']]
        if key=='N':
            job+=['--settle']
        if key=='S':
            job+=['--playout-meter']
        return job
    return args+['rtc_pulse_lab.py','year.pcm',item['case'],item['arm'],'--card','card.mp4',
                 '--queue',item['queue']]


def gpu():
    check(sys.platform=='win32','Windows required')
    result=subprocess.run(['nvidia-smi','-i','0','--query-gpu=name,utilization.gpu,memory.free',
                           '--format=csv,noheader,nounits'],capture_output=True,timeout=8,check=True)
    name,usage,free=result.stdout.decode().strip().split(', ')
    check('RTX 4090' in name and 0<=int(usage)<=25 and int(free)>=8192,'4090 absent or busy')
    check(os.environ.get('CUDA_VISIBLE_DEVICES','0')=='0','GPU selection')
    return [name,int(usage),int(free)]


def screening(x):
    # Raw browser stats may contain signaling fields. Reject, do not scrub.
    if isinstance(x,dict):
        for k,v in x.items():
            check(re.fullmatch(r'[a-zA-Z0-9_.,() -]{1,96}',k) and
                  not any(tag in k.lower()for tag in ('sdp','password','username','credential','address',
                      '_phase','keylog','candidateid','token','ssrc','prompt','message','hardwareid',
                      'ipaddr','command','auth','cookie','audio_level')),'private field')
            screening(v)
    elif isinstance(x,list):
        for v in x:
            screening(v)
    elif isinstance(x,str):
        check(len(x)<=256 and not any(t in x for t in ('\\','@',':','?','127.0.0.1','://','ssh ','<','>')),
              'unexpected text')
    else:
        check(x is None or type(x) in (bool,int,float) and math.isfinite(x),'number')


def execute(key,item):
    before=gpu()
    start=time.time()
    job=subprocess.run(command(key,item),cwd=HERE,stdin=subprocess.DEVNULL,capture_output=True,
                       timeout=103 if key in PAUSE_SERIES else 145,
                       creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    value=dict(slot=item['slot'],gpu=before,start=round(start,3),elapsed=round(time.time()-start,3),
               rc=job.returncode,stderr=len(job.stderr),data=json.loads(job.stdout))
    check(value['data'].get('scenario') in (None,item.get('case')),'unexpected worker')
    screening(value)
    return value


def progress(key,plan,files,folders):
    offset=0
    for folder in folders:
        check(folder.is_dir() and not folder.is_symlink(),'bad batch')
        meta=json.loads((folder/'plan.json').read_bytes())
        check(meta==dict(plan=wire(plan[offset:],key),files=files),'changed order or inputs')
        captured=sorted(x.name for x in folder.iterdir() if x.name!='plan.json')
        for name in captured:
            check(offset<len(plan) and name==plan[offset]['slot']+'.json','unexpected slot')
            item=json.loads((folder/name).read_bytes())
            check(item['slot']==plan[offset]['slot'],'receipt')
            screening(item)
            offset+=1
    return offset


def batch_dirs(dest):
    result=sorted(dest.iterdir())
    check(all(r.name==f'run{i:02}' for i,r in enumerate(result,1)),'batch order')
    return result


def run(key,dest,limit=None):
    plan,files=prepare(key)
    check(limit is None or 1<=limit<=len(plan),'limit')
    dest.mkdir(exist_ok=True)
    # Keep simultaneous invocations from interleaving one series. A hard crash
    # leaves a visible marker and requires review before a manual resume.
    guard=dest.with_name(dest.name+'.running')
    with guard.open('x',encoding='utf8')as stream:
        stream.write(key)
    try:
        folders=batch_dirs(dest)
        start=progress(key,plan,files,folders)
        check(start<len(plan) and len(folders)<99,'no more trials')
        gpu()
        pending=plan[start:]
        batch=dest/f'run{len(folders)+1:02}'
        batch.mkdir()
        (batch/'plan.json').write_text(json.dumps(dict(plan=wire(pending,key),files=files),indent=2),
                                       encoding='utf8',newline='\n')
        for p in pending[:limit]:
            value=execute(key,p)
            with (batch/(p['slot']+'.json')).open('xb')as out:
                out.write(json.dumps(value,separators=(',',':'),allow_nan=False).encode())
            print(p['slot'],value['rc'],value['elapsed'],flush=True)
            if value['rc'] or value['stderr']:
                raise RuntimeError('Check the retained failure before continuing')
    finally:
        guard.unlink()


def restore(source,dest,key):
    check(key in LABEL or key in ('W','I','J'),'unknown series')
    dest.mkdir()
    seen=set()
    with ZipFile(source)as archive:
        entries=archive.infolist()
        check(0<len(entries)<=180 and sum(x.file_size for x in entries)<=64000000,'size')
        for entry in entries:
            match=re.fullmatch(r'(run[0-9]{2})/(plan|'+key+r'[0-9]{2})[.]json',entry.filename)
            check(match and entry.filename==entry.orig_filename and entry.filename not in seen and
                  0<entry.file_size<=8000000,'archive member')
            seen.add(entry.filename)
            folder=dest/match[1]
            folder.mkdir(exist_ok=True)
            data=archive.read(entry)
            screening(json.loads(data))
            (folder/(match[2]+'.json')).write_bytes(data)
    return batch_dirs(dest)


def audit(key,records,dest):
    plan,files=prepare(key)
    with tempfile.TemporaryDirectory()as temp:
        folders=batch_dirs(records) if records.is_dir() else restore(records,Path(temp)/'packets',key)
        if folders:
            recorded=json.loads((folders[0]/'plan.json').read_bytes())['files']
            if recorded!=files:
                digest=sha256(json.dumps(recorded,sort_keys=True).encode()).hexdigest()
                check(digest in (LEGACY.get(key),PRIOR_H.get(key),PRIOR_N.get(key)),'unregistered inputs')
                files=recorded
        check(progress(key,plan,files,folders)>0,'no trials')
        lockfile=HERE/lock(key)
        if key=='Z':
            from rtc_gap_balance import audit as evaluate
            runs,groups=evaluate(lockfile,folders,dest)
        elif key=='S':
            from rtc_meter_audit import audit as evaluate
            runs,groups=evaluate(lockfile,folders,dest)
        elif key in ('U','H','N'):
            from rtc_gap_audit import audit as evaluate
            runs,groups=evaluate(lockfile,folders,dest,direct=key!='U',settle=key=='N')
        else:
            from rtc_queue_audit import audit as evaluate
            runs,_,_,_,groups=evaluate(lockfile,folders,dest,retest=key=='V')
    measured=sum(r['state']=='measured' for r in runs)
    paired=sum(g['state']=='paired'for g in groups)
    print(key,measured,'/',len(runs),'measured',paired,'/',len(groups),'paired')
    if key=='Z':
        from rtc_gap_balance import comparisons
        blocks=comparisons(runs)[1]
        if any(b['state']!='paired' for b in blocks):
            return False
    return measured==len(runs) and paired==len(groups)


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    modes=cli.add_subparsers(dest='mode',required=True)
    pack=modes.add_parser('pack',help='From a checkout, prepare the sealed local tools and calibration files')
    for name in ('card','clip','dest'):
        pack.add_argument(name,type=Path)
    for mode in ('check','run','audit'):
        group=modes.add_parser(mode)
        group.add_argument('series',choices=list(LABEL))
        if mode=='audit':
            group.add_argument('records',type=Path)
        if mode!='check':
            group.add_argument('dest',type=Path)
        if mode=='run':
            group.add_argument('--limit',type=int,help='Take this many slots from the next registered position')
    opts=cli.parse_args()
    if opts.mode=='pack':
        data=package(opts.card,opts.clip,opts.dest)
        print(data['series'],len(data['files']),fingerprint(opts.dest))
    elif opts.mode=='check':
        plan,files=prepare(opts.series)
        print(opts.series,len(plan),'slots',len(files),'inputs')
    elif opts.mode=='run':
        run(opts.series,opts.dest,opts.limit)
    elif not audit(opts.series,opts.records,opts.dest):
        return 2
    return 0


if __name__=='__main__':
    sys.exit(main())
