"""Bounded RTC observations and a rate-limited request for a fresh video frame."""
import asyncio
import gc
import os
import threading
from collections import deque
from pathlib import Path
import time
import weakref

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


class RateExposure:
    """Per-peer, non-overlapping four-window diagnostic. Never controls media."""

    FIELDS = ('window_ms', 'video_kbps', 'framesDecoded', 'framesReceived',
              'max_frame_bytes', 'sent_frames', 'freezeCount')

    def __init__(self, peer):
        self.peer = weakref.ref(peer)
        self.pending = []
        self.completed = 0
        self.latest = None

    def observe(self, row):
        self.pending.append({k: row.get(k) for k in self.FIELDS})
        if len(self.pending) < 4:
            return
        group, self.pending = self.pending, []
        self.completed += 1
        result = self.latest = dict(block=self.completed, valid=0)
        for w in group:
            if any(type(w[k]) is not int or not 0 <= w[k] <= 10**10 for k in self.FIELDS[:-1]):
                return result
            if not 500 <= w['window_ms'] <= 1800 or not w['max_frame_bytes'] or not w['sent_frames']:
                return result
        span = sum(w['window_ms'] for w in group)
        total = sum(w['window_ms'] * w['video_kbps'] for w in group)
        decoded = sum(w['framesDecoded'] for w in group)
        low = sum(w['video_kbps'] < 1100 for w in group) >= 3 and total < 1100 * span
        result.update(valid=1, span_ms=span, mean_kbps=round(total/span, 2),
                      low=int(low), decoded_fps=round(decoded*1000/span, 3))
        if all(type(w['freezeCount']) is int and w['freezeCount'] >= 0 for w in group):
            freezes = sum(w['freezeCount'] for w in group)
            result.update(freezes=freezes, low_smooth=int(low and not freezes and decoded*1000 >= 49*span))
        return result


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

    # Opt-in, numeric receiver telemetry. Missing counter deltas stay absent.
    playout_limits=dict(playout_epoch=1000000,playout_sequence=10000000,playout_idle=1,playout_playing=1,
                        playout_before_ms=240,playout_after_ms=240,audio_clock_hz=192000,
                        audio_concealed=1000000,audio_silent=1000000,audio_inserted=1000000,
                        audio_removed=1000000,audio_emitted=1000000,video_emitted=10000)
    for kind in ('audio','video'):
        for field in ('buffer_us','minimum_us','target_us'):
            playout_limits[kind+'_'+field]=60000000

    @staticmethod
    def freeze_totals(data, sequence):
        """Accept only mutually consistent integers from an opted-in meter."""
        first = data.get('freeze_first')
        if type(first) is not int or not 2 <= first <= sequence:
            return {}
        skipped = data.get('feedback_withheld')
        if type(skipped) is not int or not 0 <= skipped <= sequence - first:
            return {}
        result = dict(freeze_first=first, feedback_withheld=skipped)
        # The current row was actually received, so it cannot be withheld.
        # On the first row there is no prior contribution.
        for key, total, limit in (('freezeCount', 'freeze_total', 10000),
                                  ('freeze_ms', 'freeze_total_ms', 60000)):
            now, summed = data.get(key), data.get(total)
            if (type(now) is not int or type(summed) is not int or not 0 <= now <= limit
                    or not now <= summed <= now + (sequence - first) * limit):
                return {}
            result[total] = summed
        return result

    @classmethod
    def playout_metrics(cls,data):
        if type(data.get('playout_meter')) is not int or data['playout_meter']!=1:
            return {}
        out={k:v for k,limit in cls.playout_limits.items()
             if type(v:=data.get(k)) is int and 0<=v<=limit}
        if (not out.get('playout_epoch') or not out.get('playout_sequence') or
                'playout_idle' not in out or 'playout_playing' not in out):
            return {}
        for k in ('playout_before_ms','playout_after_ms'):
            if out.get(k) not in (60,90,120,240):
                out.pop(k,None)
        for kind in ('audio','video'):
            if not out.get(kind+'_emitted'):
                for field in ('buffer_us','minimum_us','target_us'):
                    out.pop(kind+'_'+field,None)
        if not out.get('audio_clock_hz'):
            out.pop('audio_clock_hz',None)
        if out.get('audio_silent',0)>out.get('audio_concealed',-1):
            out.pop('audio_silent',None)
        out.update(cls.freeze_totals(data, out['playout_sequence']))
        return dict(out,playout_meter=1)

    @staticmethod
    def frame_pairs(data):
        """All-or-nothing bounded diagnostic. Preserve ordinary feedback on failure."""
        raw = data.get('frame_pairs')
        if raw is None:
            return {}
        fields = ('callbacks', 'intervals', 'invalid', 'gaps', 'overflow')
        bad = {'frame_pairs_invalid': 1}
        if type(raw) is not dict or set(raw) != {*fields, 'events'}:
            return bad
        if not all(type(raw[k]) is int and 0 <= raw[k] <= 4096 for k in fields):
            return bad
        count, intervals, invalid, gaps, overflow = (raw[k] for k in fields)
        events = raw['events']
        if (intervals + invalid > count or gaps > intervals or type(events) is not list or
                len(events) != min(gaps, 8) or overflow != gaps - len(events)):
            return bad
        copy = []
        previous = 0
        for event in events:
            if type(event) is not list or len(event) != 5:
                return bad
            at, step, present_us, receive_us, decode_us = event
            if (not all(type(v) is int for v in event[:3]) or
                    not previous < at <= count or not 1 <= step <= 100000 or
                    not 120000 <= present_us <= 60000000 or
                    (step != 1 and receive_us is not None) or
                    any(v is not None and (type(v) is not int or not 0 <= v <= 60000000)
                        for v in event[3:])):
                return bad
            previous = at
            copy.append([at, step, present_us, receive_us, decode_us])
        return {'frame_pairs': {**{k: raw[k] for k in fields}, 'events': copy}}

    def __init__(self,directory):
        self.directory = Path(directory)
        self.windows = deque(maxlen=60)
        self.exposure = None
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
        self.exposure = None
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

    def observe(self, data, turn=None, validation=False, *, pc=None, playout_meter=False, frame_pairs=False, rate_exposure=False):
        enabled = validation is True and rate_exposure is True and pc is not None
        if self.exposure is not None and (not enabled or self.exposure.peer() is not pc):
            self.exposure = None
        now = time.monotonic()
        if not isinstance(data,dict) or (self.last is not None and now-self.last<.5):
            return
        safe = {k:v for k,limit in self.limits.items()
                if type(v:=data.get(k)) is int and 0<=v<=limit}
        if safe.get('window_ms',0)<250 or 'framesDecoded' not in safe:
            return
        if validation and playout_meter is True:
            safe.update(self.playout_metrics(data))
            if frame_pairs is True and safe.get('playout_meter') == 1:
                safe.update(self.frame_pairs(data))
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
        if enabled:
            if self.exposure is None:
                try:
                    self.exposure = RateExposure(pc)
                except TypeError:
                    pass  # No weak reference support. Never keep the peer alive for diagnostics.
            if self.exposure is not None:
                result = self.exposure.observe(safe)
                if result is not None:
                    safe = dict(safe, rate_exposure=dict(result))
        area = 'validation-timing' if validation else 'timing'
        enqueue(self.directory/area/'media.jsonl',
                dict(safe,time_ms=round(time.time()*1000),validation=validation,
                     release_id=_id(os.getenv('MULTI_AVATAR_RELEASE_ID')),turn_id=_id((turn or {}).get('id'))))

    def summary(self):
        return dict(latest=self.windows[-1] if self.windows else None,
                    **({'rate_exposure': dict(self.exposure.latest)}
                       if self.exposure and self.exposure.latest and self.exposure.peer() is not None else {}),
                    age_ms=round((time.monotonic()-self.last)*1000) if self.last is not None else None,
                    windows=len(self.windows),stalled=sum(w['state']!='receiving' for w in self.windows))
