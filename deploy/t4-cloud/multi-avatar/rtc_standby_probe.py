"""Bounded diagnostics for one isolated standby test. Contains no connection logic."""
from concurrent.futures import ThreadPoolExecutor
import json
import math
import re
import subprocess
import time


STANDBY_FLAGS = ('session_present','rtc_connected','provider_connected','wake_listening','voice_awake')
STANDBY_COUNTS = ('mic_bytes','audio_queue','model_connects','wake_checks','wake_detections')
RESOURCE_FIELDS = ('gpu0_used_mib','gpu0_util','container_mib')
SAMPLE_FIELDS = ('elapsed_ms', *STANDBY_FLAGS, *STANDBY_COUNTS, 'render_error',
                 *RESOURCE_FIELDS,'read_ms')


def memory_mib(value):
    m=re.fullmatch(r'\s*([0-9]+(?:\.[0-9]+)?)(B|KiB|MiB|GiB)\s*/.*',value)
    if m:
        return round(float(m[1])*{'B':1/1048576, 'KiB':1/1024, 'MiB':1, 'GiB':1024}[m[2]],3)


def standby_resources(container_id):
    if not re.fullmatch('[a-f0-9]{64}',container_id):
        raise ValueError('A previously verified isolated container ID is required')
    start=time.monotonic()
    result={}
    def query(args):
        return subprocess.check_output(args,text=True,stderr=subprocess.DEVNULL,timeout=5).strip()
    try:
        used,util=map(int,query(['nvidia-smi','-i','0','--query-gpu=memory.used,utilization.gpu',
                                 '--format=csv,noheader,nounits']).split(','))
        if used>=0 and 0<=util<=100:
            result.update(gpu0_used_mib=used,gpu0_util=util)
    except (OSError,subprocess.SubprocessError,ValueError):
        pass
    try:
        ram=memory_mib(query(['docker','stats','--no-stream','--format','{{.MemUsage}}',container_id]))
        if ram is not None and math.isfinite(ram):
            result['container_mib']=ram
    except (OSError,subprocess.SubprocessError,ValueError):
        pass
    result['read_ms']=round((time.monotonic()-start)*1000)
    return result


def standby_sample(status, elapsed_ms):
    # Health also contains persona settings. Never forward the full object.
    result=dict(elapsed_ms=elapsed_ms)
    for k in STANDBY_FLAGS:
        if type(status.get(k)) is bool:
            result[k]=int(status[k])
    for k in STANDBY_COUNTS:
        if type(status.get(k)) is int and status[k]>=0:
            result[k]=status[k]
    if 'render_error' in status:
        result['render_error']=int(bool(status['render_error']))
    return result


class StandbyProbe:
    """Read low-frequency resource data off the load guard's critical path."""
    def __init__(self,key,container_id,*,clock=time.monotonic,query=standby_resources):
        if not re.fullmatch('[a-f0-9]{12}',key) or not re.fullmatch('[a-f0-9]{64}',container_id):
            raise ValueError('Missing isolated trial identity')
        self.key,self.container_id=key,container_id
        self.clock,self.query=clock,query
        self.start=self.next=clock()
        self.worker=ThreadPoolExecutor(max_workers=1)
        self.pending=None

    def poll(self,status):
        if status.get('release_id')!=self.key:
            raise ValueError('Standby trial changed')
        row=None
        if self.pending is not None:
            if not self.pending.done():
                return
            row=self.sample
            extra=self.pending.result()
            row.update({k:extra[k] for k in (*RESOURCE_FIELDS,'read_ms') if k in extra})
            self.pending=None
        now=self.clock()
        if now>=self.next:
            self.sample=standby_sample(status,round((now-self.start)*1000))
            self.pending=self.worker.submit(self.query,self.container_id)
            self.next=self.start+30*(int((now-self.start)//30)+1)
        return row

    def close(self):
        # The only task is already running, with bounded subprocess timeouts.
        self.worker.shutdown(wait=False)


def decode_sample(line,last_ms=-1):
    row=json.loads(line)
    if (not isinstance(row,dict) or not set(row).issubset(SAMPLE_FIELDS)
            or type(row.get('elapsed_ms')) is not int
            or any(type(v) not in (int,float) or not 0 <= v < 2**53
                   or k!='container_mib' and type(v) is not int for k,v in row.items())
            or any(row.get(k,0) not in (0,1) for k in (*STANDBY_FLAGS,'render_error'))
            or row.get('gpu0_util',0)>100 or row['elapsed_ms']<=last_ms):
        raise ValueError('Invalid or out-of-order standby sample')
    return row


def read_samples(path):
    result=[]
    with path.open(encoding='utf8') as f:
        for line in f:
            result.append(decode_sample(line,result[-1]['elapsed_ms'] if result else -1))
    return result


class StandbyWriter:
    """Persist only complete allowlisted resource messages, including on an SSH disconnect."""
    def __init__(self,path):
        self.path=path
        self.partial=b''
        self.last=-1

    def receive(self,chunk):
        lines=(self.partial+chunk).split(b'\n')
        self.partial=lines.pop()
        if len(self.partial)>16384:
            raise ValueError('Unterminated standby message')
        for line in lines:
            if line.startswith(b'resources '):
                row=decode_sample(line[10:],self.last)
                with self.path.open('x' if self.last<0 else 'a',encoding='utf8',newline='') as f:
                    f.write(json.dumps(row,separators=(',',':'))+'\n')
                self.last=row['elapsed_ms']
