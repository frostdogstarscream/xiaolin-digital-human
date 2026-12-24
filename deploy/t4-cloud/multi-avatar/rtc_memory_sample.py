"""Read-only RAM breakdown for a single, named and labelled RTC test container."""
import json
from pathlib import Path
import re
import subprocess
import time


def docker(*argv):
    return subprocess.check_output(['docker',*argv],stderr=subprocess.DEVNULL,
                                   timeout=4,text=True).strip()


def target(key):
    if not re.fullmatch('[a-f0-9]{12}',key):
        raise ValueError('Expected a trial identity')
    name='render-ab-'+key
    fields='{{.Id}} {{.Name}} {{.State.Pid}} {{.RestartCount}} {{.State.Running}} {{index .Config.Labels "render.ab"}}'
    cid,reported,pid,restarts,up,label=docker('inspect','-f',fields,name).split()
    if (not re.fullmatch('[a-f0-9]{64}',cid) or reported!='/'+name or label!=key or
            int(pid)<=1 or restarts!='0' or up!='true'):
        raise ValueError('Not the requested active trial')
    return cid,int(pid)


def membership(pid,cid):
    levels=(Path('/proc')/str(pid)/'cgroup').read_text().splitlines()
    for entry in levels:
        _,system,relative=entry.split(':',2)
        if not system or 'memory' in system.split(','):
            if (relative.startswith('/') and '..' not in Path(relative).parts and
                    Path(relative).name in (cid,'docker-'+cid+'.scope')):
                home=Path('/sys/fs/cgroup/memory' if system else '/sys/fs/cgroup')
                return home/relative.lstrip('/')
    raise ValueError('Missing container memory cgroup')


def memory(group):
    record={}
    wanted=('anon','file','inactive_file','active_file','file_dirty','slab','sock','kernel',
            'rss','cache','mapped_file','shmem','total_rss','total_cache','total_inactive_file')
    if (group/'memory.stat').is_file():
        for line in (group/'memory.stat').read_text().splitlines():
            name,value=line.split()
            if name in wanted and value.isdecimal():
                record['cg_'+name+'_kib']=int(value)//1024
    for file in ('memory.current','memory.usage_in_bytes'):
        path=group/file
        if path.is_file():
            record['cg_kib']=int(path.read_text())//1024
            break
    return record


def sample(key,identity,root):
    cid,pid=identity
    if target(key)!=identity:
        raise ValueError('Trial changed')
    group=membership(pid,cid)
    if group!=root:
        raise ValueError('Memory scope changed')
    stats=memory(group)
    pids=list(map(int,docker('top',cid,'-eo','pid').splitlines()[1:]))
    if pid not in pids or len(pids)>64 or len(set(pids))!=len(pids):
        raise ValueError('Unrecognized trial process set')
    names={'VmSize':'virtual_kib','VmRSS':'resident_kib','RssAnon':'anon_kib',
           'RssFile':'file_kib','RssShmem':'shared_kib','VmData':'data_kib',
           'Threads':'threads','VmSwap':'swap_kib','VmHWM':'resident_high_kib'}
    rows=[]
    for n in pids:
        if n<=1 or membership(n,cid)!=group:
            raise ValueError('Not a trial worker')
        row={}
        for line in (Path('/proc')/str(n)/'status').read_text().splitlines():
            k,_,rest=line.partition(':')
            if k in names:
                row[names[k]]=int(rest.split()[0])
        if membership(n,cid)!=group or not row.get('resident_kib'):
            raise ValueError('Trial worker unavailable')
        rows.append(row)
    for field in names.values():
        if all(field in r for r in rows):
            stats[field]=sum(r[field] for r in rows)
    stats['processes']=len(rows)
    largest=max(rows,key=lambda r:r['resident_kib'])
    for k in ('resident_kib','anon_kib','data_kib','threads'):
        if k in largest:
            stats['largest_'+k]=largest[k]
    return stats


def observe(key,samples=61,step=30):
    if not 1<=samples<=90 or step not in (15,30,60):
        raise ValueError('Unsupported sampling window')
    identity=target(key)
    root=membership(identity[1],identity[0])
    start=time.monotonic()
    for i in range(samples):
        time.sleep(max(0,start+i*step-time.monotonic()))
        t=time.monotonic()
        try:
            row=sample(key,identity,root)
        except (OSError,ValueError,subprocess.SubprocessError):
            row={'unavailable':1}
        row.update(index=i,elapsed_ms=round((t-start)*1000),read_ms=round((time.monotonic()-t)*1000))
        print(json.dumps(row,separators=(',',':')),flush=True)
        if row.get('unavailable'):
            break
