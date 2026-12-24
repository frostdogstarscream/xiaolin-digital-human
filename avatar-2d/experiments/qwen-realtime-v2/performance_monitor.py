"""Bounded RTC observations and a rate-limited request for a fresh video frame."""
import asyncio
import gc
import os
import threading
from collections import deque
from pathlib import Path
import time

from rtc_transport import VideoPacer, recover_video
from reply_trace import enqueue, _id


class MediaProbe:
    """Session-scoped high-water marks. Keep no frames, audio, or request text."""

    def __init__(self):
        self.loop = self.timer = self.expected = self.last_video = self.gc_start = None
        self.gc_ms = self.loop_ms = self.video_ms = 0.
        self.count = 0
        self.lock = threading.Lock()

    def start(self, *, collect_gc=False):
        if self.loop is not None:
            return
        self.loop = asyncio.get_running_loop()
        self._tick()
        if collect_gc:
            gc.callbacks.append(self._gc)

    def _tick(self):
        now = self.loop.time()
        if self.expected is not None:
            self.loop_ms = max(self.loop_ms, (now-self.expected)*1000)
        self.expected = now+.05
        self.timer = self.loop.call_at(self.expected, self._tick)

    def _gc(self, phase, info):
        if phase == 'start':
            self.gc_start = time.monotonic()
        elif self.gc_start is not None:
            self.gc_ms = max(self.gc_ms, (time.monotonic()-self.gc_start)*1000)
            self.gc_start = None

    def pushed(self, now):
        # The renderer pushes batches on its own thread.
        with self.lock:
            if self.last_video is not None:
                self.video_ms = max(self.video_ms, (now-self.last_video)*1000)
            self.last_video = now
            self.count += 1

    def snapshot(self):
        with self.lock:
            gap, count = self.video_ms, self.count
            self.video_ms = self.count = 0
        row = dict(push_gap_ms=round(gap, 1), pushed_frames=count,
                   loop_delay_ms=round(self.loop_ms, 1), gc_ms=round(self.gc_ms, 1))
        self.gc_ms = self.loop_ms = 0.
        return row

    def close(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self._gc in gc.callbacks:
            gc.callbacks.remove(self._gc)
        self.loop = self.expected = None


class PerformanceMonitor:
    limits = dict(route_id=3,window_ms=4000,rtt_ms=120000,decoded_fps=500,presented_fps=500,
                  framesReceived=10000,framesDecoded=10000,framesDropped=10000,keyFramesDecoded=10000,
                  nackCount=100000,pliCount=10000,freezeCount=10000,can_refresh=1,
                  stall_ms=3600000,recover_stream=1,reconnect_idle=1,playout_target_ms=240,playout_held=1,
                  stats_timeouts=1000000,stats_skips=1000000,
                  playout_align=1,playout_eligible=1,
                  callback_skips=10000,present_gap_ms=60000,receive_gap_ms=60000,
                  freeze_ms=60000,decode_peak_ms=60000,video_jitter_ms=60000,
                  audio_jitter_ms=60000,av_estimate_ms=60000)
    for kind in ('audio','video'):
        for field in ('received','lost','kbps','buffer_ms'):
            limits[kind+'_'+field]=1000000

    def __init__(self,directory):
        self.directory = Path(directory)
        self.windows = deque(maxlen=60)
        self.last = None
        self.probe = None
        self.last_refresh = None
        self.zero_decode = 0

    def start(self, *, validation=False):
        if self.probe is None:
            self.probe = MediaProbe()
            self.probe.start(collect_gc=validation)
        return self.probe

    def close(self):
        if self.probe:
            self.probe.close()
            self.probe = None

    def finish_transport(self, pacer):
        """Private validation counters left when the browser has stopped feedback."""
        if not isinstance(pacer,VideoPacer) or not pacer.tx:
            return
        tail=pacer.snapshot()
        if self.last is not None:
            tail['feedback_gap_ms']=round((time.monotonic()-self.last)*1000)
        enqueue(self.directory/'validation-timing'/'media.jsonl',
                dict(tail,time_ms=round(time.time()*1000),validation=True,tx_final=1,
                     release_id=_id(os.getenv('MULTI_AVATAR_RELEASE_ID'))))

    def observe(self, data, turn=None, validation=False, *, pc=None):
        now = time.monotonic()
        if not isinstance(data,dict) or (self.last is not None and now-self.last<.5):
            return
        safe = {k:v for k,limit in self.limits.items()
                if type(v:=data.get(k)) is int and 0<=v<=limit}
        if safe.get('window_ms',0)<250 or 'framesDecoded' not in safe:
            return
        safe['state'] = ('no_packets' if safe.get('video_received')==0 else
                         'incomplete_frames' if safe.get('framesReceived')==0 and safe['framesDecoded']==0 else
                         'decoder_stalled' if safe['framesDecoded']==0 else
                         'presentation_stalled' if safe.get('presented_fps')==0 else 'receiving')
        if isinstance(getattr(pc,'video_pacer',None),VideoPacer):
            safe.update(pc.video_pacer.snapshot())
            if pc.video_pacer.tx and self.last is not None:
                safe['feedback_gap_ms']=round((now-self.last)*1000)
            pc.video_pacer.observe_path(safe)
        if self.probe:
            safe.update(self.probe.snapshot())
        recover_video(self,pc,now,safe)
        self.last = now
        self.windows.append(safe)
        area = 'validation-timing' if validation else 'timing'
        enqueue(self.directory/area/'media.jsonl',
                dict(safe,time_ms=round(time.time()*1000),validation=validation,
                     release_id=_id(os.getenv('MULTI_AVATAR_RELEASE_ID')),turn_id=_id((turn or {}).get('id'))))

    def summary(self):
        return dict(latest=self.windows[-1] if self.windows else None,
                    age_ms=round((time.monotonic()-self.last)*1000) if self.last is not None else None,
                    windows=len(self.windows),stalled=sum(w['state']!='receiving' for w in self.windows))
