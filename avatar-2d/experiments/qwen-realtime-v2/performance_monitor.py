"""Bounded, content-free RTC observations. Browser metrics never control the encoder."""
from collections import deque
from pathlib import Path
import time

from reply_trace import enqueue, _id


class PerformanceMonitor:
    limits = dict(window_ms=4000,rtt_ms=120000,decoded_fps=500,presented_fps=500,
                  framesReceived=10000,framesDecoded=10000,framesDropped=10000,keyFramesDecoded=10000,
                  nackCount=100000,pliCount=10000,freezeCount=10000)
    for kind in ('audio','video'):
        for field in ('received','lost','kbps','buffer_ms'):
            limits[kind+'_'+field]=1000000

    def __init__(self,directory):
        self.directory = Path(directory)
        self.windows = deque(maxlen=60)
        self.last = None

    def observe(self, data, turn=None, validation=False):
        now = time.monotonic()
        if not isinstance(data,dict) or (self.last is not None and now-self.last<.5):
            return
        safe = {k:v for k,limit in self.limits.items()
                if type(v:=data.get(k)) is int and 0<=v<=limit}
        if safe.get('window_ms',0)<250 or 'framesDecoded' not in safe:
            return
        self.last = now
        safe['state'] = ('no_packets' if safe.get('video_received')==0 else
                         'incomplete_frames' if safe.get('framesReceived')==0 and safe['framesDecoded']==0 else
                         'decoder_stalled' if safe['framesDecoded']==0 else
                         'presentation_stalled' if safe.get('presented_fps')==0 else 'receiving')
        self.windows.append(safe)
        area = 'validation-timing' if validation else 'timing'
        enqueue(self.directory/area/'media.jsonl',
                dict(safe,time_ms=round(time.time()*1000),turn_id=_id((turn or {}).get('id'))))

    def summary(self):
        return dict(latest=self.windows[-1] if self.windows else None,
                    age_ms=round((time.monotonic()-self.last)*1000) if self.last is not None else None,
                    windows=len(self.windows),stalled=sum(w['state']!='receiving' for w in self.windows))
