"""Diagnostic payload appended only to a pinned, unactivated B4.9 archive.

One isolated WebRTC session per process. Never capture frame contents, user
data, argument values, source text, full paths or individual allocations.
"""
import os
from pathlib import Path
import re
import time
import tracemalloc

# Stable numeric group IDs. For an unknown module the line is suppressed.
FILES = (
    'other','performance_monitor.py','gateway50.py','engine50.py','engine_baseline.py',
    'idle_scheduler.py','motion_transitions.py','rtc_transport.py','video_policy.py',
    'voice_input.py','voice_engine.py','wake_gate.py','reply_trace.py','fay_bridge.py',
    'basereal.py','webrtc.py','rtcrtpsender.py','rtcrtpreceiver.py','rtcdtlstransport.py',
    'rtcicetransport.py','rtcpeerconnection.py','rtp.py','ice.py','turn.py','stun.py',
    'h264.py','opus.py','base_events.py','selector_events.py','tasks.py','events.py',
    'sslproto.py','futures.py','queues.py','streams.py','thread.py','threading.py',
    'web_ws.py','http_websocket.py','web_protocol.py','web_request.py','web_response.py',
    'web_log.py','log.py','tracemalloc.py','client_proto.py','connector.py','web.py',
    'enum.py','weakref.py','_weakrefset.py','contextlib.py','functools.py','dataclasses.py',
    'typing.py','helpers.py','_parser.py','base_subprocess.py','logging/__init__.py',
    'json/encoder.py','json/decoder.py','av/__init__.py','numpy/__init__.py',
    'rtcrtpparameters.py','stats.py','asyncio_queue.py','protocols.py',
    'web_server.py','pyopenssl.py','rtcsessiondescription.py','datetime.py',
    'fractions.py','client_reqrep.py','queue.py','signal.py','mediastreams.py',
    'jitterbuffer.py','media.py','router.py','encoder50.py','playback_commands.py',
    'turn_manager.py','motion.py','dialogue.py','dialogue_log.py','session_lifetime.py',
    'model.py','serializers.py','handlers.py','fay_client.py','av/frame.py',
)
_INDEX={path:n for n,path in enumerate(FILES)}
STEPS=(120,360,600,840,1080,1320)


def group_allocations(snapshot):
    groups={}
    for item in snapshot.statistics('lineno'):
        frame=item.traceback[0]
        parts=frame.filename.replace('\\','/').rsplit('/',2)[-2:]
        idx=_INDEX.get('/'.join(parts),_INDEX.get(parts[-1],0))
        key=idx,frame.lineno if idx and 0<frame.lineno<100000 else 0
        entry=groups.setdefault(key,[0,0])
        entry[0]+=item.size
        entry[1]+=item.count
    # Report largest lines by size, with a separate total for smaller sites.
    rows=sorted(([k,n,b,c] for (k,n),(b,c) in groups.items()),key=lambda r:(-r[2],r[0],r[1]))
    return dict(sites=rows[:96],other_bytes=sum(r[2] for r in rows[96:]),
                other_blocks=sum(r[3] for r in rows[96:]),site_count=len(rows))


def ram_fields():
    # The application only reads its own counters. No map or process names.
    fields={'VmRSS':'resident_kib','RssAnon':'anon_kib','RssFile':'file_kib',
            'RssShmem':'shared_kib','Threads':'threads','VmData':'data_kib'}
    row={}
    for line in Path('/proc/self/status').read_text().splitlines():
        name,_,value=line.partition(':')
        if name in fields:
            row[fields[name]]=int(value.split()[0])
    return row


def allocation_trial(root,env):
    release=env.get('MULTI_AVATAR_RELEASE_ID','')
    if (not re.fullmatch('[0-9a-f]{12}',release)
            or env.get('AVATAR_RTC_RAM_TRACE')!='1' or env.get('AVATAR_RTC_TRIAL')!='b3'
            or env.get('AVATAR_RTC_SLICE')!='1' or env.get('QWEN_DEMO_PORT')!='8792'
            or env.get('QWEN_DEMO_ORIGIN')!='https://127.0.0.1:6445'):
        return False
    flag=root/'.validating'
    try:
        return (flag.is_file() and not flag.is_symlink() and flag.stat().st_size<=16 and
                flag.read_text().strip()==release and not (root/'activated.json').exists())
    except (OSError,UnicodeError):
        return False


class AllocationSamples:
    def __init__(self,write):
        self.write=write
        self.started=time.monotonic()
        self.active=False
        self.done=False
        self.next=0

    def close(self):
        self.done=True
        if self.active:
            self.active=False
            if tracemalloc.is_tracing():
                tracemalloc.stop()

    def poll(self,now,root=Path('/formal')):
        if self.done:
            return
        try:
            age=now-self.started
            if age<70:
                return
            if not allocation_trial(root,os.environ):
                self.close()
                return
            if not self.active:
                if tracemalloc.is_tracing():
                    self.done=True
                    return
                tracemalloc.start(1)
                self.active=True
            if age<STEPS[self.next]:
                return
            begin=time.monotonic()
            row=ram_fields()
            row['traced_bytes'],row['peak_bytes']=tracemalloc.get_traced_memory()
            row['overhead_bytes']=tracemalloc.get_tracemalloc_memory()
            row.update(group_allocations(tracemalloc.take_snapshot()))
            row.update(index=self.next,elapsed_ms=round(age*1000),
                       sample_ms=round((time.monotonic()-begin)*1000))
            self.write(row)
            self.next+=1
            if self.next==len(STEPS):
                self.close()
        except Exception:
            # Observability must not take down rendering or leave tracing on.
            self.close()
