"""Bounded RTC observations and a rate-limited request for a fresh video frame."""
import asyncio
import gc
import os
import threading
from collections import deque
from pathlib import Path
import time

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


class VideoPacer:
    """Pace only the original video SSRC, without queuing frames or touching PTS."""

    def __init__(self, send, ssrc, clock=time.monotonic, sleep=asyncio.sleep, *, enabled=True):
        self.send, self.ssrc = send, ssrc.to_bytes(4, 'big')
        self.clock, self.sleep = clock, sleep
        self.enabled = enabled
        self._hooks = []
        self.packet_count = 0
        self.last_seq = None
        self.timestamp = self.last_frame = None
        self.reset_stats()

    def _hook(self, owner, name, value):
        attrs = vars(owner)
        self._hooks.append((owner, name, name in attrs, attrs.get(name), value))
        setattr(owner, name, value)

    def detach(self, pc):
        """Undo just this probe's overrides, preserving any subsequent owner's hooks."""
        for owner, name, existed, original, installed in reversed(self._hooks):
            if vars(owner).get(name) is installed:
                if existed:
                    setattr(owner, name, original)
                else:
                    delattr(owner, name)
        self._hooks.clear()
        if getattr(pc, "video_pacer", None) is self:
            del pc.video_pacer

    @classmethod
    def install(cls, pc, sender, *, enabled=True):
        # aiortc 1.14 has no public pacing API. Scope this to one DTLS
        # transport after BUNDLE has selected it. Never patch a global class.
        transport = sender.transport
        if not callable(getattr(transport, '_send_rtp', None)) or not hasattr(sender, '_ssrc'):
            return
        pacer = cls(transport._send_rtp, sender._ssrc, enabled=enabled)
        encode = getattr(sender, '_next_encoded_frame', None)
        if not callable(encode):
            return
        async def encode_and_count(codec):
            frame = await encode(codec)
            pacer.packet_count = len(frame.payloads) if frame else 0
            return frame
        pacer._hook(sender, "_next_encoded_frame", encode_and_count)
        history = getattr(sender, '_RTCRtpSender__rtp_history', None)
        retransmit = getattr(sender, '_retransmit', None)
        if isinstance(history, dict) and callable(retransmit):
            from aiortc.rtcrtpsender import RTP_HISTORY_SIZE
            async def observe_nack(seq):
                packet = history.get(seq % RTP_HISTORY_SIZE)
                pacer.requests += 1
                if not packet or packet.sequence_number != seq:
                    pacer.misses += 1
                if pacer.last_seq is not None and 128 <= (pacer.last_seq-seq) % 65536 < 512:
                    pacer.late += 1
                return await retransmit(seq)
            pacer._hook(sender, "_retransmit", observe_nack)
        pacer._hook(transport, "_send_rtp", pacer)
        pc.video_pacer = pacer

    def reset_stats(self):
        self.peak = self.waits = self.frames = 0
        self.requests = self.misses = self.late = self.peak_burst = 0
        self.longest = self.oversleep = self.frame_gap = 0.

    def snapshot(self):
        row = dict(send_gap_ms=round(self.frame_gap*1000, 1), sent_frames=self.frames,
                   paced_frames=self.frames if self.enabled else 0, max_frame_bytes=self.peak,
                   nack_requests=self.requests, history_misses=self.misses, nack_age_128_511=self.late,
                   max_burst_bytes=self.peak_burst,
                   pacing_waits=self.waits, max_pacing_ms=round(self.longest*1000, 2),
                   max_pacing_oversleep_ms=round(self.oversleep*1000, 2))
        self.reset_stats()
        return row

    async def __call__(self, packet):
        # Exclude RTCP (including compound packets), audio, and RTX.
        if len(packet)>=12 and not 192<=packet[1]<=223 and packet[8:12]==self.ssrc:
            stamp = packet[4:8]
            if self.timestamp != stamp:
                self.timestamp, self.start, self.size, self.waited = stamp, self.clock(), 0, 0.
                if self.last_frame is not None:
                    self.frame_gap = max(self.frame_gap, self.start-self.last_frame)
                self.last_frame = self.start
                self.frames += 1
                self.index = self.burst = 0
                self.count = self.packet_count
            self.last_seq = int.from_bytes(packet[2:4], 'big')
            # Spread the *whole* access unit across at most 15 ms. Compute
            # each deadline from the frame start, so late wakeups don't add up.
            groups = min(9, (self.count+4)//5) if self.enabled else 0
            slot = self.index*groups//max(1,self.count)
            target = min(.015, self.count*.00048)*slot/max(1,groups-1)
            delay = target - (self.clock()-self.start)
            if delay > .0005 and self.index < self.count:
                before = self.clock()
                await self.sleep(delay)
                elapsed = self.clock()-before
                self.oversleep = max(self.oversleep,elapsed-delay)
                self.waited += elapsed
                self.longest = max(self.longest,self.waited)
                self.waits += 1
                self.burst = 0
            self.index += 1
            self.burst += len(packet)
            self.peak_burst = max(self.peak_burst,self.burst)
            self.size += len(packet)
            self.peak = max(self.peak,self.size)
        return await self.send(packet)


class PerformanceMonitor:
    limits = dict(window_ms=4000,rtt_ms=120000,decoded_fps=500,presented_fps=500,
                  framesReceived=10000,framesDecoded=10000,framesDropped=10000,keyFramesDecoded=10000,
                  nackCount=100000,pliCount=10000,freezeCount=10000,can_refresh=1,
                  stall_ms=3600000,recover_stream=1,reconnect_idle=1)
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

    def _recover_video(self, pc, now, row):
        # Only this session's active video sender. Never let client metrics
        # change bitrate, resolution, frame rate or audio/video buffering.
        if (not pc or pc.connectionState!='connected' or not row.get('can_refresh')
                or row.get('framesDecoded')!=0 or row.get('video_received',0)<=0):
            self.zero_decode = 0
            return
        if self.last is None or now-self.last>1.8:
            self.zero_decode = 0
        self.zero_decode += 1
        if self.zero_decode < 2 or (self.last_refresh is not None and now-self.last_refresh<3):
            return
        self.last_refresh = now
        row['refresh_requested'] = 0
        try:
            for sender in pc.getSenders():
                if getattr(getattr(sender,'track',None),'kind',None)=='video':
                    # aiortc uses the same synchronous hook for inbound PLI.
                    send_keyframe = getattr(sender,'_send_keyframe',None)
                    if callable(send_keyframe):
                        send_keyframe()
                        row['refresh_requested'] = 1
                    break
        except Exception:
            # Feedback is best effort, including during peer teardown.
            return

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
        if self.probe:
            safe.update(self.probe.snapshot())
        self._recover_video(pc,now,safe)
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
