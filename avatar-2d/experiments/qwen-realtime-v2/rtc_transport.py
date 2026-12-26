"""WebRTC transport policy, per-peer video pacing and decoder recovery."""
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import time
import weakref

from video_policy import MainPreparation, configure_history, public_bundle_offer


@dataclass(frozen=True)
class TransportPolicy:
    bundle_host: str | None = None
    early_render: bool = False
    pacing: bool = False
    probe: bool = False
    playout_ms: int | None = None
    smooth: bool = False
    trial: str = ''
    trace_sends: bool = False
    yield_repeats: bool = False
    slice_tcp: bool = False
    tcp_buffer: str = ''
    small_tcp: bool = False
    relay_start: bool = False
    repair_meter: bool = False
    relay_recovery: bool = False
    stats_timeout: bool = False
    standby_release: bool = False
    main_trial: bool = False
    rate_meter: bool = False
    media_clock: bool = False
    playout_meter: bool = False
    frame_pairs: bool = False
    send_time: str = ''
    repair_burst: str = ''
    peer_deadline: bool = False
    media_grace: bool = False
    wake_delivery: bool = False
    rate_exposure: bool = False
    repair_budget: str = ''
    initial_route: str = ''
    verified_release: bool = False
    stall_cooldown: bool = False
    repair_refs: str = ''

    @classmethod
    def resolve(cls, *, bundle_host, studio, root=Path('/formal'), env=None):
        env = os.environ if env is None else env
        trial = ''
        if studio and (root/'.validating').is_file() and not (root/'activated.json').exists():
            trial = env.get('AVATAR_RTC_TRIAL', '')
            if trial not in ('', 'smooth', 'buffer', 'quick', 'headstart', 'history', 'retry', 'combo', 'stable', 'b3'):
                raise ValueError('Unknown media trial')
        smooth = trial in ('smooth','combo','stable','b3')
        buffer = env.get('AVATAR_RTC_BUFFER','') if trial=='b3' else ''
        if buffer not in ('','1','fixed','align'):
            raise ValueError('Unknown TCP playout trial')
        if buffer=='align' and (env.get('AVATAR_RTC_SLICE')!='1' or
                any(env.get(k)=='1' for k in ('AVATAR_RTC_SMALL','AVATAR_RTC_YIELD','AVATAR_RTC_TX_TRACE'))):
            raise ValueError('Isolate the TCP queue trial')
        start = env.get('AVATAR_RTC_RELAY_START','') if trial=='b3' else ''
        meter = env.get('AVATAR_RTC_REPAIR_METER','') if trial=='b3' else ''
        recovery = env.get('AVATAR_RTC_RELAY_RECOVERY','') if trial=='b3' else ''
        watch = env.get('AVATAR_RTC_STATS_TIMEOUT','') if trial=='b3' else ''
        if watch and (watch!='1' or recovery!='1'):
            raise ValueError('Stats timeout requires the isolated relay recovery trial')
        release = env.get('AVATAR_RTC_STANDBY_RELEASE','') if trial=='b3' else ''
        verified = release=='verified'
        if verified and (env.get('AVATAR_RTC_PATH_PROOF')!='1' or not bundle_host):
            raise ValueError('Verified retirement requires the mapped two-way route trial')
        if release and (release not in ('1','verified') or recovery!='1' or watch):
            raise ValueError('Isolate confirmed release on relay recovery')
        deadline = env.get('AVATAR_RTC_PEER_DEADLINE','') if trial=='b3' else ''
        if deadline and (deadline!='1' or recovery!='1' or not bundle_host or watch or release
                         or env.get('AVATAR_RTC_PATH_PROOF')):
            raise ValueError('Isolate the media connection deadline trial')
        grace = env.get('AVATAR_RTC_MEDIA_GRACE','') if trial=='b3' else ''
        if grace and (grace!='1' or deadline!='1' or any(env.get('AVATAR_RTC_'+key) for key in (
                'MAIN', 'RATE_METER', 'RATE_EXPOSURE', 'MEDIA_CLOCK', 'PLAYOUT_METER',
                'FRAME_PAIRS', 'WAKE_DELIVERY', 'SEND_TIME', 'REPAIR_BURST', 'REPAIR_BUDGET',
                'INITIAL_ROUTE', 'REPAIR_REFS', 'STALL_COOLDOWN', 'OPUS'))):
            raise ValueError('Isolate the paired-media grace trial')
        cooldown = env.get('AVATAR_RTC_STALL_COOLDOWN','') if trial=='b3' else ''
        if cooldown and (cooldown!='1' or recovery!='1' or not bundle_host or watch or release
                         or deadline or env.get('AVATAR_RTC_PATH_PROOF')):
            raise ValueError('Isolate the cross-peer stall cooldown trial')
        main = env.get('AVATAR_RTC_MAIN','') if trial=='b3' else ''
        rates = env.get('AVATAR_RTC_RATE_METER','') if trial=='b3' else ''
        exposure = env.get('AVATAR_RTC_RATE_EXPOSURE','') if trial=='b3' else ''
        if exposure and (exposure!='1' or rates!='1'):
            raise ValueError('Rate exposure requires the isolated encoder trace')
        clock = env.get('AVATAR_RTC_MEDIA_CLOCK','') if trial=='b3' else ''
        playout = env.get('AVATAR_RTC_PLAYOUT_METER','') if trial=='b3' else ''
        pairs = env.get('AVATAR_RTC_FRAME_PAIRS','') if trial=='b3' else ''
        wake_delivery = env.get('AVATAR_RTC_WAKE_DELIVERY','') if trial=='b3' else ''
        if wake_delivery and (wake_delivery!='1' or playout!='1'):
            raise ValueError('Wake delivery diagnostics require the isolated playout meter')
        if pairs and (pairs!='1' or playout!='1'):
            raise ValueError('Frame-pair diagnostics require the isolated playout meter')
        send_time = env.get('AVATAR_RTC_SEND_TIME','') if trial=='b3' else ''
        burst = env.get('AVATAR_RTC_REPAIR_BURST','') if trial=='b3' else ''
        budget = env.get('AVATAR_RTC_REPAIR_BUDGET','') if trial=='b3' else ''
        initial = env.get('AVATAR_RTC_INITIAL_ROUTE','') if trial=='b3' else ''
        refs = env.get('AVATAR_RTC_REPAIR_REFS','') if trial=='b3' else ''
        if refs and (refs not in ('strong','weak') or env.get('AVATAR_RTC_SLICE')!='1'
                     or any((initial, budget, burst, main, recovery, meter, playout, clock, rates, start,
                             buffer, send_time, env.get('AVATAR_RTC_PATH_PROOF'), env.get('AVATAR_RTC_OPUS')))
                     or any(env.get(k)=='1' for k in (
                         'AVATAR_RTC_SMALL','AVATAR_RTC_YIELD','AVATAR_RTC_TX_TRACE'))):
            raise ValueError('Isolate the repair reference trial')
        if initial and (initial not in ('observe','early') or env.get('AVATAR_RTC_SLICE')!='1'
                        or any((budget, burst, main, recovery, meter, playout, clock, rates, start, buffer,
                                send_time, env.get('AVATAR_RTC_PATH_PROOF')))
                        or any(env.get(k)=='1' for k in (
                            'AVATAR_RTC_SMALL','AVATAR_RTC_YIELD','AVATAR_RTC_TX_TRACE'))):
            raise ValueError('Isolate the initial TCP route trial')
        if budget and (budget not in ('observe','limit') or env.get('AVATAR_RTC_SLICE')!='1'
                       or burst or main or recovery or meter or playout or clock or rates or start or buffer
                       or any(env.get(k)=='1' for k in (
                           'AVATAR_RTC_SMALL','AVATAR_RTC_YIELD','AVATAR_RTC_TX_TRACE'))):
            raise ValueError('Isolate the TCP repair budget trial')
        if burst and (burst not in ('observe','yield') or env.get('AVATAR_RTC_SLICE')!='1'
                      or main or recovery or meter or playout or clock or rates or start or buffer
                      or any(env.get(k)=='1' for k in (
                          'AVATAR_RTC_SMALL','AVATAR_RTC_YIELD','AVATAR_RTC_TX_TRACE'))):
            raise ValueError('Isolate the repair burst trial')
        if send_time and (send_time not in ('observe','pace') or rates!='1'):
            raise ValueError('Send-time trial requires the isolated encoder rate trace')
        if playout and (playout!='1' or env.get('AVATAR_RTC_SLICE')!='1' or main or recovery or meter
                        or clock or rates or start or buffer or any(env.get(k)=='1' for k in (
                            'AVATAR_RTC_SMALL','AVATAR_RTC_YIELD','AVATAR_RTC_TX_TRACE'))):
            raise ValueError('Isolate the receiver playout meter')
        if clock and (clock!='1' or env.get('AVATAR_RTC_SLICE')!='1' or main or recovery or meter
                      or rates or start or buffer or any(env.get(k)=='1' for k in (
                          'AVATAR_RTC_SMALL','AVATAR_RTC_YIELD','AVATAR_RTC_TX_TRACE'))):
            raise ValueError('Isolate audio and video clock observations')
        if rates and (rates!='1' or env.get('AVATAR_RTC_SLICE')!='1' or main or recovery or meter
                      or start or buffer or any(env.get(k)=='1' for k in (
                          'AVATAR_RTC_SMALL','AVATAR_RTC_YIELD','AVATAR_RTC_TX_TRACE'))):
            raise ValueError('Isolate the encoder rate trace')
        if main and (main!='6800' or env.get('AVATAR_RTC_SLICE')!='1' or recovery or meter or start or buffer
                     or any(env.get(k)=='1' for k in ('AVATAR_RTC_SMALL','AVATAR_RTC_YIELD','AVATAR_RTC_TX_TRACE'))):
            raise ValueError('Isolate the Main trial')
        if recovery and (recovery!='1' or env.get('AVATAR_RTC_SLICE')!='1' or meter or start or buffer
                         or any(env.get(k)=='1' for k in ('AVATAR_RTC_SMALL','AVATAR_RTC_YIELD','AVATAR_RTC_TX_TRACE'))):
            raise ValueError('Isolate the relay recovery trial')
        if meter and (meter!='1' or env.get('AVATAR_RTC_SLICE')!='1' or start or buffer
                      or any(env.get(k)=='1' for k in ('AVATAR_RTC_SMALL','AVATAR_RTC_TX_TRACE'))):
            raise ValueError('Isolate the TCP repair trial')
        if start and (start!='5m' or env.get('AVATAR_RTC_SLICE')!='1' or buffer
                      or any(env.get(k)=='1' for k in ('AVATAR_RTC_SMALL','AVATAR_RTC_YIELD','AVATAR_RTC_TX_TRACE'))):
            raise ValueError('Incompatible relay startup trial')
        return cls(bundle_host=bundle_host, early_render=studio,
                   pacing=smooth or env.get('XIAOLIN_RTP_PACING')=='1',
                   probe=env.get('XIAOLIN_RTP_PROBE')=='1',
                   playout_ms=(90 if trial=='buffer' else 60) if studio else None,
                   smooth=smooth, trial=trial,
                   trace_sends=trial=='b3' and env.get('AVATAR_RTC_TX_TRACE')=='1',
                   slice_tcp=trial=='b3' and env.get('AVATAR_RTC_SLICE')=='1',
                   small_tcp=(trial=='b3' and env.get('AVATAR_RTC_SLICE')=='1'
                              and env.get('AVATAR_RTC_SMALL')=='1'),
                   tcp_buffer='hold' if buffer=='1' else buffer,
                   relay_start=bool(start),
                   repair_meter=bool(meter),
                   relay_recovery=bool(recovery), stats_timeout=bool(watch), stall_cooldown=bool(cooldown),
                   standby_release=bool(release), verified_release=verified, peer_deadline=bool(deadline),
                   media_grace=bool(grace),
                   main_trial=bool(main), rate_meter=bool(rates), media_clock=bool(clock),
                   rate_exposure=bool(exposure), repair_budget=budget, initial_route=initial, repair_refs=refs,
                   wake_delivery=bool(wake_delivery), playout_meter=bool(playout), frame_pairs=bool(pairs), send_time=send_time, repair_burst=burst,
                   yield_repeats=trial=='b3' and env.get('AVATAR_RTC_YIELD')=='1')

    def history(self, sender_module, *, dedicated):
        # aiortc reads the same ring size for insertion and retransmission.
        # Only a dedicated, isolated trial process can expand this at startup.
        size = configure_history(sender_module, peizong=dedicated)
        if dedicated and size == 512 and self.trial in ('history', 'combo', 'stable', 'b3'):
            sender_module.RTP_HISTORY_SIZE = size = 1024
        return size

    def summary(self):
        return dict(pacing=self.pacing, playout_ms=self.playout_ms,
                    smooth=self.smooth, trial=self.trial,
                    **({'slice_tcp': True} if self.slice_tcp else {}),
                    **({'small_tcp': True} if self.small_tcp else {}),
                    **({'relay_start': '5m'} if self.relay_start else {}),
                    **({'initial_route': self.initial_route} if self.initial_route else {}),
                    **({'repair_refs': self.repair_refs} if self.repair_refs else {}),
                   **({'repair_budget': self.repair_budget} if self.repair_budget else {}),
                    **({'repair_burst': self.repair_burst} if self.repair_burst else {}),
                    **({'repair_meter': True} if self.repair_meter else {}),
                    **({'rate_meter': True} if self.rate_meter else {}),
                    **({'send_time': self.send_time} if self.send_time else {}),
                    **({'playout_meter': True} if self.playout_meter else {}),
                    **({'frame_pairs': True} if self.frame_pairs else {}),
                    **({'rate_exposure': True} if self.rate_exposure else {}),
                    **({'wake_delivery': True} if self.wake_delivery else {}),
                    **({'media_clock': True} if self.media_clock else {}),
                    **({'main_kbps': 6800} if self.main_trial else {}),
                    **({'relay_recovery': True} if self.relay_recovery else {}),
                    **({'stats_timeout': True} if self.stats_timeout else {}),
                    **({'peer_deadline': True} if self.peer_deadline else {}),
                    **({'media_grace': True} if self.media_grace else {}),
                    **({'stall_cooldown': True} if self.stall_cooldown else {}),
                    **({'standby_release': True} if self.standby_release else {}),
                    **({'verified_release': True} if self.verified_release else {}),
                    **({'tcp_buffer': self.tcp_buffer} if self.tcp_buffer else {}),
                    **({'yield_repeats': True} if self.yield_repeats else {}),
                    **({'trace_sends': True} if self.trace_sends else {}))


@contextmanager
def direct_gather_budget(sender, enabled):
    """Bound redundant server discovery for a single mapped, bundled peer."""
    ice = getattr(getattr(getattr(sender, 'transport', None), 'transport', None), 'iceGatherer', None)
    conn = getattr(ice, '_connection', None)
    gather = getattr(conn, 'get_component_candidates', None)
    if not enabled or not callable(gather) or getattr(ice, 'state', '') != 'new':
        yield
        return
    # The pinned cloud transport creates the mapped host candidate first.
    # Its timeout applies only to supplementary STUN/TURN discovery.
    async def bounded(component, addresses, timeout=5):
        return await gather(component, addresses, timeout=min(timeout, .35))

    original = vars(conn).get('get_component_candidates')
    conn.get_component_candidates = bounded
    try:
        yield
    finally:
        if conn.get_component_candidates is bounded:
            if original is None:
                del conn.get_component_candidates
            else:
                conn.get_component_candidates = original


def relay_only_offer(sdp):
    """Check the unfiltered offer. Relay type alone does not identify TURN/TCP."""
    candidates = [line.split() for line in sdp.splitlines() if line.startswith('a=candidate:')]
    return bool(candidates) and all(len(row)>=8 and row[6:8]==['typ','relay'] for row in candidates)


class EncoderRates:
    """Observe one pre-opened H264 encoder without supplying or overriding rate hints.

    Feedback is applied on the sender's event loop. Encoding runs on one
    executor thread. Publish completed records separately. A change while
    encode() is running does not establish which rate that picture used.
    """
    def __init__(self, encoder, clock=time.perf_counter_ns):
        self.inner = encoder
        self.clock = clock
        self.origin = clock()
        self.first = self.feedback = self.first_low = None
        self.feedbacks = self.frames = self.bytes = self.low = 0
        self.encode_errors = self.feedback_errors = 0
        self.latest = {}
        self.initial = dict(rate_start=encoder.target_bitrate,
                            rate_open=self._context_rate())

    def _context_rate(self):
        return getattr(getattr(self.inner,'codec',None),'bit_rate',None)

    def _stamp(self):
        return (self.clock()-self.origin)//1000

    @property
    def target_bitrate(self):
        return self.inner.target_bitrate

    @target_bitrate.setter
    def target_bitrate(self, requested):
        if self.feedback is None:
            start = self._stamp()
        try:
            self.inner.target_bitrate = requested
        except Exception:
            self.feedback_errors += 1
            raise
        applied = self.inner.target_bitrate
        if self.feedback is None:
            self.feedback = dict(rate_feedback_us=start, rate_applied_us=self._stamp(),
                                 rate_requested=requested, rate_accepted=applied)
        self.feedbacks += 1
        if self.first_low is None and type(applied) is int and 0 < applied < 1_100_000:
            self.first_low = dict(rate_floor_us=self._stamp(), rate_floor_frame=self.frames,
                                  rate_floor_request=requested, rate_floor_applied=applied)

    def encode(self, *args, **kwargs):
        # Never retain an input frame, a packet or an extra reference to a codec.
        first = self.first is None
        if first:
            begin = self._stamp()
            before = self.inner.target_bitrate
        try:
            result = self.inner.encode(*args, **kwargs)
        except Exception:
            self.encode_errors += 1
            raise
        if first:
            end = self._stamp()
        ctx = self._context_rate()
        payloads = result[0] if isinstance(result, tuple) and result else None
        if isinstance(payloads, list) and all(type(p) is bytes for p in payloads):
            size = sum(map(len, payloads))
            self.bytes += size
        else:
            # Never iterate or consume an unexpected lazy result.
            self.encode_errors += 1
            size = None
        if first:
            self.first = dict(rate_first_us=begin, rate_encoded_us=end, rate_input=before,
                              rate_output=self.inner.target_bitrate, rate_codec=ctx,
                              rate_payload=size)
        self.frames += 1
        if type(ctx) is int and 0 < ctx < 1_100_000:
            self.low += 1
        self.latest = dict(rate_encoded=self.frames, rate_bytes=self.bytes, rate_low=self.low,
                           rate_current=ctx)
        return result

    def pack(self, *args, **kwargs):
        return self.inner.pack(*args, **kwargs)

    def snapshot(self):
        record = dict(self.initial, **(self.feedback or {}), **(self.first_low or {}),
                      **(self.first or {}), **self.latest,
                      rate_target=self.inner.target_bitrate, rate_updates=self.feedbacks,
                      rate_errors=self.encode_errors+self.feedback_errors)
        return {k:v for k,v in record.items() if type(v) is int and v >= 0}


class RelayEncoder:
    """One isolated, budgeted relay. All changes run on the sender event loop."""

    def __init__(self, encoder):
        self.inner = encoder
        self.original = encoder.target_bitrate
        self.frames = self.reason = 0

    def begin(self):
        if not self.reason and self.inner.target_bitrate == self.original:
            self.inner.target_bitrate = 5_000_000
        else:
            self.reason = 1

    @classmethod
    def wrap(cls, encoder):
        if getattr(encoder, 'target_bitrate', None)!=8_000_000:
            return encoder
        return cls(encoder)

    @property
    def target_bitrate(self):
        return self.inner.target_bitrate

    @target_bitrate.setter
    def target_bitrate(self, value):
        # aiortc passes native REMB here, including a value equal to the hint.
        # Never restore over valid feedback, even when the estimate is lower.
        self.inner.target_bitrate = value
        if not self.reason:
            self.reason = 1

    def encode(self, *args, **kwargs):
        return self.inner.encode(*args, **kwargs)

    def pack(self, *args, **kwargs):
        return self.inner.pack(*args, **kwargs)

    def release(self, reason):
        if not self.reason:
            self.inner.target_bitrate = self.original
            self.reason = reason

    def sent(self):
        if not self.reason:
            self.frames += 1
            if self.frames >= 50:
                self.release(2)


async def negotiate_media(pc,player,sdp,preparation=None, *, policy=None):
    from aiortc import RTCSessionDescription, RTCRtpSender
    policy = policy or TransportPolicy()
    # aiortc selects common codecs in setRemoteDescription. Setting preferences
    # afterwards leaves VP8 first on a normal browser offer.
    pc.addTrack(player.audio)
    pc.addTrack(player.video)
    video=next(t for t in pc.getTransceivers() if t.kind=='video')
    codecs=RTCRtpSender.getCapabilities('video').codecs
    video.setCodecPreferences(sorted(codecs,key=lambda c:c.name not in ('H264','rtx')))
    direct = (policy.trial == 'b3' and getattr(pc, '_xiaolin_cloud', False)
              and ' typ relay' not in sdp)
    startup = policy.relay_start and relay_only_offer(sdp)
    filtered = public_bundle_offer(sdp, policy.bundle_host, direct_trial=direct)
    short_gather = direct and filtered != sdp
    sdp = filtered
    await pc.setRemoteDescription(RTCSessionDescription(type='offer',sdp=sdp))
    if preparation is not None:
        if isinstance(preparation,MainPreparation):
            await preparation.bind_trial(video,sdp,policy.main_trial and preparation.confirmed is True)
        elif policy.rate_meter:
            await preparation.bind(video, wrap=EncoderRates)
        elif startup:
            await preparation.bind(video, wrap=RelayEncoder.wrap)
        else:
            await preparation.bind(video)
    if policy.pacing or policy.probe or getattr(player,'trace_sender',False):
        VideoPacer.install(pc, video.sender, enabled=policy.pacing, smooth=policy.smooth,
                           coalesce=policy.trial in ('stable','b3'), fine=policy.trial=='b3',
                           slice_tcp=policy.slice_tcp, small_tcp=policy.small_tcp, startup=startup,
                           repair_meter=policy.repair_meter, rate_meter=policy.rate_meter,
                           media_clock=policy.media_clock, send_time=policy.send_time,
                           repair_burst=policy.repair_burst, repair_budget=policy.repair_budget,
                           initial_route=policy.initial_route, repair_refs=policy.repair_refs,
                           extensions=getattr(video, '_headerExtensions', ()) if policy.send_time else (),
                           trace_sends=policy.trace_sends, yield_repeats=policy.yield_repeats)
    answer = await pc.createAnswer()
    if policy.early_render and callable(getattr(player, "prepare_render", None)):
        player.prepare_render()
    with direct_gather_budget(video.sender, short_gather):
        await pc.setLocalDescription(answer)


def selected_video_codec(sdp):
    payload=re.search(r'^m=video\s+\d+\s+\S+\s+(\d+)',sdp,re.M)
    if not payload:return None
    match=re.search(r'^a=rtpmap:'+payload.group(1)+r'\s+([\w-]+)/',sdp,re.M)
    return match.group(1) if match else None


class SendCounters:
    """Per-stream counters at the DTLS send boundary, without packet retention."""

    def __init__(self):
        self.expected = None
        self.pending = 0
        self.sent = 0
        self.last = None
        self.reset()

    def reset(self):
        self.attempts = self.completed = self.errors = self.cancelled = 0
        self.gaps = self.late = self.peak = 0
        self.size = self.interval = 0

    def begin(self, sequence):
        self.attempts += 1
        self.pending += 1
        if self.expected is not None:
            jump = (sequence - self.expected) & 0xffff
            if jump >= 0x8000:
                self.late += 1
                return
            self.gaps += jump
        self.expected = (sequence + 1) & 0xffff

    def snapshot(self, row, name):
        prefix = 'tx_' + name + '_'
        for key in ('attempts', 'completed', 'errors', 'cancelled', 'pending', 'gaps', 'late'):
            row[prefix + key] = getattr(self, key)
        row[prefix + 'peak_ms'] = round(self.peak * 1000, 2)
        row[prefix + 'bytes'] = self.size
        row[prefix + 'total'] = self.sent
        row[prefix + 'interval_ms'] = round(self.interval * 1000, 2)
        # Keep the next sequence and in-flight sends across window boundaries.
        self.reset()


class PlayoutClock:
    """Relate two 20 ms encoders to their original RTP clocks, without payloads.

    Only for short 50 Hz validation trials. The 24 low bits cover 186 s
    at 90 kHz. Stop accepting that mapping before the first ambiguity.
    """
    MASK = (1 << 24) - 1
    STEPS = {'audio': 960, 'video': 1800}
    MAX_UNITS = 6000

    def __init__(self):
        self.sources = {}
        self.origins = {}
        self.pending = {}
        self.count = dict.fromkeys(self.STEPS, 0)
        self.invalid = 0

    def attach(self, pacer, pc, video):
        audio = [s for s in pc.getSenders() if s.transport is video.transport and
                 getattr(getattr(s, 'track', None), 'kind', None) == 'audio']
        if len(audio) != 1:
            return
        senders = {'audio': audio[0], 'video': video}
        ids = [getattr(s, '_ssrc', None) for s in senders.values()]
        if (not all(type(v) is int and 0 <= v < 2**32 for v in ids)
                or len(set(ids)) != 2 or getattr(video, '_rtx_ssrc', None) in ids
                or not all(callable(getattr(s, '_next_encoded_frame', None)) for s in senders.values())):
            return
        for kind, sender in senders.items():
            self.sources[sender._ssrc.to_bytes(4, 'big')] = kind
            self._observe_encoder(pacer, sender, kind)
        send = pacer.send

        async def observe_rtp(packet):
            if self.pending and len(packet) >= 12 and packet[0] >> 6 == 2 and not 192 <= packet[1] <= 223:
                stream = self.sources.get(bytes(packet[8:12]))
                if stream in self.pending:
                    self.packet(stream, int.from_bytes(packet[4:8], 'big'))
            return await send(packet)

        pacer._hook(pacer, "send", observe_rtp)

    def _observe_encoder(self, pacer, sender, kind):
        encode = sender._next_encoded_frame

        async def measure(codec):
            frame = await encode(codec)
            if frame and frame.payloads:
                self.encoded(kind, getattr(frame, 'timestamp', None))
            return frame

        pacer._hook(sender, '_next_encoded_frame', measure)

    def encoded(self, kind, stamp):
        if (type(stamp) is not int or self.count[kind] >= self.MAX_UNITS
                or stamp != self.count[kind] * self.STEPS[kind] or kind in self.pending):
            self.invalid += 1
            return
        self.pending[kind] = stamp

    def packet(self, kind, stamp):
        source = self.pending.pop(kind)
        origin = (stamp - source) & self.MASK
        if self.origins.setdefault(kind, origin) != origin:
            self.invalid += 1
        self.count[kind] += 1

    def snapshot(self):
        row = dict(clock_bound=int(len(self.sources) == 2), clock_faults=self.invalid)
        for kind, count in self.count.items():
            row['clock_' + kind + '_units'] = count
            # Report only the first few windows. The offline join discards
            # phase values before writing the public, relative measurements.
            if kind in self.origins and count < 250:
                row['clock_' + kind + '_phase'] = self.origins[kind]
        return row


class PacedSendTime:
    """Measure a waited original packet just before handing it back to aiortc.

    Preserve the byte layout, every other extension, RTP time, and history.
    A negotiation without a unique ID is an observation failure, not a call
    to synthesize a new extension. No state is shared across senders.
    """
    URI = 'http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time'
    MASK = (1 << 24) - 1
    TICKS = 1 << 18

    def __init__(self, mode, extensions, ntp):
        if mode not in ('observe', 'pace'):
            raise ValueError('Unknown send-time experiment')
        self.apply = mode == 'pace'
        self.ntp = ntp
        self.task = None
        self.extension = None
        ids = [getattr(x, 'id', None) for x in extensions]
        matched = [i for i, x in zip(ids, extensions) if getattr(x, 'uri', None) == self.URI]
        if (len(matched) == 1 and type(matched[0]) is int and 0 < matched[0] <= 255
                and ids.count(matched[0]) == 1):
            self.extension = matched[0]
        self.reset()

    def reset(self):
        self.waited = self.measured = self.changed = 0
        self.other_task = self.missing = self.unstable = 0
        self.total_us = self.peak_us = self.wait_us = 0

    def snapshot(self):
        row = dict(stamp_supported=int(self.extension is not None), stamp_active=int(self.apply),
                   stamp_waited=self.waited, stamp_measured=self.measured, stamp_changed=self.changed,
                   stamp_other_task=self.other_task, stamp_missing=self.missing,
                   stamp_unstable=self.unstable, stamp_total_us=self.total_us,
                   stamp_peak_us=self.peak_us, stamp_wait_us=self.wait_us)
        self.reset()
        return row

    def offset(self, packet):
        # aiortc 1.14 emits 0xBEDE or 0x1000. Do not reserialize a packet:
        # the sender may also have negotiated extensions unknown to this tool.
        if (self.extension is None or len(packet) < 16 or packet[0] & 0xf0 != 0x90
                or 192 <= packet[1] <= 223):
            return None
        header = 12 + 4 * (packet[0] & 15)
        if header + 4 > len(packet):
            return None
        profile = packet[header:header+2]
        if profile not in (b'\xbe\xde', b'\x10\x00'):
            return None
        pos = header + 4
        end = pos + 4 * int.from_bytes(packet[header+2:pos], 'big')
        if end >= len(packet):
            return None
        found = None
        while pos < end:
            tag = packet[pos]
            pos += 1
            if not tag:
                continue
            if profile == b'\xbe\xde':
                tag, size = tag >> 4, (tag & 15) + 1
                if tag in (0, 15):
                    return None
            else:
                if pos >= end:
                    return None
                size = packet[pos]
                pos += 1
            if pos + size > end:
                return None
            if tag == self.extension:
                if found is not None or size != 3:
                    return None
                found = pos
            pos += size
        return found

    def after_wait(self, packet, elapsed):
        self.waited += 1
        if not self.task or self.task() is not asyncio.current_task():
            self.other_task += 1
            return packet
        pos = self.offset(packet)
        if pos is None:
            self.missing += 1
            return packet
        old = int.from_bytes(packet[pos:pos+3], 'big')
        try:
            now = (self.ntp() >> 14) & self.MASK
        except (OSError, OverflowError, ValueError, TypeError):
            self.unstable += 1
            return packet
        # The extension wraps every 64 seconds. Do not refresh stale packets
        # or guess a timestamp after discontinuities in either source clock.
        age = ((now - old) & self.MASK) / self.TICKS
        if not (0 < elapsed <= .050 and 0 < age <= .050 and abs(age - elapsed) <= .005):
            self.unstable += 1
            return packet
        us = round(age * 1_000_000)
        self.measured += 1
        self.total_us += us
        self.wait_us += round(elapsed * 1_000_000)
        self.peak_us = max(self.peak_us, us)
        if not self.apply:
            return packet
        self.changed += 1
        return packet[:pos] + now.to_bytes(3, 'big') + packet[pos+3:]


class RepairReferences:
    """Keep the identity test, but let the sender own the packet's lifetime.

    A slot may be replaced while an RTX is in flight. Only the exact object at
    successful completion can be remembered. Sequence numbers and id() alone
    both admit reuse. The probe never edits the sender's history.
    """
    def __init__(self, mode, history, recent):
        if mode not in ("strong", "weak"):
            raise ValueError("Unknown repair reference mode")
        self.weak = mode == "weak"
        self.history, self.recent = history, recent
        self.fallback = 0

    def remember(self, packet):
        if self.weak:
            try:
                return weakref.ref(packet)
            except TypeError:
                # An alternate sender may not support weak references.
                # Preserve its behaviour and flag that run as unverified.
                self.fallback += 1
        return packet

    @staticmethod
    def resolve(saved):
        return saved() if isinstance(saved, weakref.ReferenceType) else saved

    def snapshot(self):
        expired = stale = payload = 0
        for slot, entry in self.recent.items():
            packet = self.resolve(entry[0])
            if packet is None:
                expired += 1
            elif self.history.get(slot) is not packet:
                # Another owner can also hold a stale packet alive. This is
                # visible payload, not a measurement of exclusive ownership.
                stale += 1
                payload += len(packet.payload)
        return dict(rtx_ref_weak=int(self.weak), rtx_ref_slots=len(self.recent),
                    rtx_ref_expired=expired, rtx_ref_stale=stale, rtx_ref_bytes=payload,
                    rtx_ref_fallback=self.fallback)


class RepairBudget:
    """Bound only *repeat* video payload on a freshly observed TCP relay.

    Count requests admitted by the pre-existing repeat guard. A history
    miss, first repair on this path, other SSRC, or expired path cannot
    spend the allowance. Snapshot boundaries do not refill it.
    """
    CAPACITY = 32 * 1024
    PER_SECOND = 64 * 1024

    def __init__(self, mode):
        if mode not in ('observe', 'limit'):
            raise ValueError('Unknown repair budget trial')
        self.limit = mode == 'limit'
        self.new_path()
        self.reset_counts()

    def new_path(self):
        self.generation = object()
        self.credit = self.CAPACITY
        self.last = None

    def reset_counts(self):
        self.fresh = self.repeat = self.active = self.payload = 0
        self.over = self.over_bytes = 0

    def skip(self, now, until, previous, repeat, size):
        # The completion token comes from the invocation, not the route
        # at completion. A path change during await must never transfer it.
        if not repeat:
            self.fresh += 1
            return False
        self.repeat += 1
        if now >= until or previous[2] is not self.generation:
            return False
        if self.last is not None and now < self.last:
            self.new_path()
            return False
        self.active += 1
        self.payload += size
        if self.last is not None:
            self.credit = min(self.CAPACITY, self.credit + (now - self.last) * self.PER_SECOND)
        self.last = now
        if size <= self.credit:
            self.credit -= size
            return False
        self.over += 1
        self.over_bytes += size
        return self.limit

    def snapshot(self):
        row = dict(rtx_limit=int(self.limit), rtx_first=self.fresh, rtx_repeat=self.repeat,
                   rtx_tcp_repeat=self.active, rtx_tcp_bytes=self.payload,
                   rtx_excess=self.over, rtx_excess_bytes=self.over_bytes,
                   rtx_skipped=self.over if self.limit else 0)
        self.reset_counts()
        return row


class RepairBurst:
    """An opt-in scheduling checkpoint for tight TCP-relay NACK bursts.

    Observe completed retransmit calls on history hits, not wire deliveries.
    Never queue or discard a request. The same cadence test runs in both
    arms. Reporting a window does not break a burst.
    """
    def __init__(self, mode):
        if mode not in ("observe", "yield"):
            raise ValueError("Unknown repair burst trial")
        self.enabled = mode == "yield"
        self.last = None
        self.count = 0
        self.reset()

    def clear(self):
        self.last = None
        self.count = 0

    def complete(self, now, until):
        self.completed += 1
        if now >= until:
            self.clear()
            return False
        self.confirmed += 1
        if self.last is None or not 0 <= now - self.last < .001:
            self.count = 0
        self.last = now
        self.count += 1
        if self.count < 8:
            return False
        self.clear()
        self.groups += 1
        return self.enabled

    async def checkpoint(self, pacer):
        self.checkpoints += 1
        before = pacer.clock()
        try:
            await pacer.sleep(0)
        finally:
            self.wait_us += max(0, round((pacer.clock() - before) * 1_000_000))

    def reset(self):
        self.completed = self.confirmed = self.groups = self.checkpoints = self.wait_us = 0

    def snapshot(self):
        row = dict(rtx_burst_enabled=int(self.enabled), rtx_burst_calls=self.completed,
                   rtx_burst_tcp=self.confirmed, rtx_burst_groups=self.groups,
                   rtx_burst_yields=self.checkpoints, rtx_burst_us=self.wait_us)
        self.reset()
        return row


class InitialRoute:
    """One provisional classification. Normal feedback always supersedes it."""
    def __init__(self, mode):
        if mode not in ("observe", "early"):
            raise ValueError("Invalid initial route mode")
        self.early = mode == "early"
        self.closed = False
        self.route = 0
        self.frames = 0
        self.deadline = 0.0

    def accept(self, pacer, route):
        # Before the first report, initial_frames counts distinct video access
        # units. A hint arriving after the first 40 frames is already late.
        if (self.closed or self.route or type(route) is not int or route not in (1, 2, 3)
                or not pacer.slice_tcp or pacer.initial_frames >= 40):
            return False
        self.route = route
        self.frames = pacer.initial_frames
        if self.early and route == 3:
            self.deadline = pacer.tcp_until = pacer.clock() + 1.2
        return True

    def snapshot(self):
        return dict(initial_route=self.route, initial_early=int(self.early),
                    initial_report_frames=self.frames, initial_applied=int(bool(self.deadline)))


def accept_initial_route(session, remote, origin, message):
    """An advisory only on the local validation socket for this one session."""
    if (remote != "127.0.0.1" or origin != "https://127.0.0.1:6445"
            or session.acceptance is not True or session.closed or session.gateway.owner is not session
            or not isinstance(message, dict) or message.keys() != {"type", "session", "route"}
            or message["type"] != "initial_route" or message["session"] != session.id):
        return False
    pc = session.pc
    pacer = getattr(pc, "video_pacer", None)
    return bool(isinstance(pacer, VideoPacer) and pacer.initial_route is not None
                and pc.connectionState == "connected"
                and pacer.initial_route.accept(pacer, message["route"]))


class VideoPacer:
    """Pace only the original video SSRC, without queuing frames or touching PTS."""

    def __init__(self, send, ssrc, clock=time.monotonic, sleep=asyncio.sleep, *, enabled=True, smooth=False):
        self.send, self.ssrc = send, ssrc.to_bytes(4, 'big')
        self.clock, self.sleep = clock, sleep
        self.enabled = enabled
        self.fine = False
        self.smooth = enabled and smooth
        self._hooks = []
        self.tx = None
        self.yield_repeats = False
        self.repair_meter = False
        self.repair_burst = None
        self.repair_budget = self.initial_route = self.repair_refs = None
        self.slice_tcp = self.slicing = False
        self.small_tcp = self.small_frame = False
        self.startup = None
        self.rate_probe = self.media_clock = self.send_time = None
        self.initial_frames = self.initial_bytes = self.first_rtp_size = 0
        self.tcp_until = 0.
        self.repeat_delay = self.feedback_until = 0.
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
        if self.startup and (encoder := self.startup()) is not None:
            encoder.release(3)
        self.startup = None
        self.rate_probe = self.media_clock = self.send_time = None
        self.repair_burst = None
        self.repair_budget = self.initial_route = self.repair_refs = None
        self.tcp_until = 0.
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
    def install(cls, pc, sender, *, enabled=True, smooth=False, coalesce=False, fine=False, trace_sends=False,
                yield_repeats=False, slice_tcp=False, small_tcp=False, startup=False, repair_meter=False,
                rate_meter=False, media_clock=False, send_time='', extensions=(), repair_burst='', repair_budget='',
                initial_route='', repair_refs=''):
        # aiortc 1.14 has no public pacing API. Scope this to one DTLS
        # transport after BUNDLE has selected it. Never patch a global class.
        transport = sender.transport
        if not callable(getattr(transport, '_send_rtp', None)) or not hasattr(sender, '_ssrc'):
            return
        pacer = cls(transport._send_rtp, sender._ssrc, enabled=enabled, smooth=smooth)
        pacer.fine = fine
        pacer.slice_tcp = slice_tcp and pacer.smooth and fine
        pacer.small_tcp = small_tcp and pacer.slice_tcp
        if initial_route and pacer.slice_tcp:
            pacer.initial_route = InitialRoute(initial_route)
        if startup and pacer.slice_tcp:
            encoder = getattr(sender, '_RTCRtpSender__encoder', None)
            if isinstance(encoder, RelayEncoder):
                pacer.startup = weakref.ref(encoder)
        if rate_meter and pacer.slice_tcp:
            encoder = getattr(sender, '_RTCRtpSender__encoder', None)
            pacer.rate_probe = weakref.ref(encoder) if isinstance(encoder,EncoderRates) else False
            if send_time:
                from aiortc.clock import current_ntp_time
                pacer.send_time = PacedSendTime(send_time, extensions or (), current_ntp_time)
        pacer.yield_repeats = yield_repeats and coalesce
        pacer.repair_meter = repair_meter and pacer.slice_tcp and coalesce
        if trace_sends:
            streams = {'video': sender._ssrc, 'rtx': getattr(sender, '_rtx_ssrc', None)}
            for other in pc.getSenders():
                if (other.transport is transport and
                        getattr(getattr(other, 'track', None), 'kind', None) == 'audio'):
                    streams['audio'] = getattr(other, '_ssrc', None)
                    break
            # Skip unknown or ambiguous IDs rather than labelling unrelated traffic.
            pacer.tx = {value.to_bytes(4, 'big'): (name, SendCounters())
                        for name, value in streams.items()
                        if type(value) is int and 0 <= value < 2**32
                        and list(streams.values()).count(value) == 1}
        encode = getattr(sender, '_next_encoded_frame', None)
        if not callable(encode):
            return
        async def encode_and_count(codec):
            frame = await encode(codec)
            pacer.packet_count = len(frame.payloads) if frame else 0
            if pacer.send_time:
                task = asyncio.current_task()
                pacer.send_time.task = weakref.ref(task) if task and frame else None
            if frame and pacer.startup and (active := pacer.startup()) is not None:
                active.sent()
            return frame
        pacer._hook(sender, "_next_encoded_frame", encode_and_count)
        history = getattr(sender, '_RTCRtpSender__rtp_history', None)
        retransmit = getattr(sender, '_retransmit', None)
        if isinstance(history, dict) and callable(retransmit):
            from aiortc.rtcrtpsender import RTP_HISTORY_SIZE
            # One slot per history entry. Suppress only immediate repeats for
            # the very same video packet, never its first RTX or a wrapped seq.
            if repair_budget and coalesce and pacer.slice_tcp:
                pacer.repair_budget = RepairBudget(repair_budget)
            if repair_burst and coalesce and pacer.slice_tcp:
                pacer.repair_burst = RepairBurst(repair_burst)
            recent = {} if coalesce else None
            if repair_refs and coalesce and pacer.slice_tcp:
                pacer.repair_refs = RepairReferences(repair_refs, history, recent)
            pressure_start = None
            pressure_count = 0
            pressure_until = 0.
            async def observe_nack(seq):
                nonlocal pressure_start, pressure_count, pressure_until
                slot = seq % RTP_HISTORY_SIZE
                packet = history.get(slot)
                pacer.requests += 1
                if not packet or packet.sequence_number != seq:
                    pacer.misses += 1
                if pacer.last_seq is not None and 128 <= (pacer.last_seq-seq) % 65536 < 512:
                    pacer.late += 1
                if pacer.last_seq is not None and 512 <= (pacer.last_seq-seq) % 65536 < 1024:
                    pacer.extended += 1
                if recent is not None and packet and packet.sequence_number == seq:
                    now = pacer.clock()
                    # Repeated feedback during a relay backlog can otherwise
                    # multiply a burst faster than feedback can round-trip.
                    # Limit repeats only. A new video packet is always eligible.
                    if pressure_start is None or now - pressure_start >= .100:
                        pressure_start, pressure_count = now, 0
                    pressure_count += 1
                    if pressure_count >= 32:
                        pressure_until = now + .300
                    previous = recent.get(slot)
                    interval = .080 if now < pressure_until else .020
                    # A second NACK can arrive before the first repair reaches
                    # the receiver. Extend only the repeat guard on a busy TCP
                    # relay, with both fresh RTT and a local NACK burst.
                    refs = pacer.repair_refs
                    repeat = previous and (refs.resolve(previous[0]) if refs else previous[0]) is packet
                    age = now - previous[1] if repeat else None
                    busy = now < pressure_until and now < pacer.feedback_until
                    if pacer.repair_meter:
                        if repeat:
                            pacer.repeat_requests += 1
                            if busy and .080 <= age < pacer.repeat_delay:
                                pacer.repeat_candidates += 1
                                pacer.repeat_payload += len(packet.payload)
                        else:
                            pacer.first_requests += 1
                    if pacer.yield_repeats and busy:
                        interval = max(interval, pacer.repeat_delay)
                    if repeat and age < interval:
                        if age >= .080:
                            pacer.yielded += 1
                        pacer.duplicates += 1
                        if age >= .020:
                            pacer.pressure_skips += 1
                        return
                    budget = pacer.repair_budget
                    if budget is not None:
                        if budget.skip(now, pacer.tcp_until, previous, repeat, len(packet.payload)):
                            return
                        tag = budget.generation if now < pacer.tcp_until else None
                    result = await retransmit(seq)
                    saved = refs.remember(packet) if refs else packet
                    recent[slot] = (saved, now, tag) if budget is not None else (saved, now)
                    burst = pacer.repair_burst
                    if burst is not None and burst.complete(pacer.clock(), pacer.tcp_until):
                        await burst.checkpoint(pacer)
                    return result
                return await retransmit(seq)
            pacer._hook(sender, "_retransmit", observe_nack)
        if media_clock and pacer.slice_tcp:
            pacer.media_clock = PlayoutClock()
            pacer.media_clock.attach(pacer, pc, sender)
        pacer._hook(transport, "_send_rtp", pacer)
        pc.video_pacer = pacer
        if pacer.startup:
            encoder.begin()

    def observe_path(self, row):
        if self.initial_route is not None:
            self.initial_route.closed = True
        if (self.startup and row.get('route_id') in (1,2)
                and (encoder := self.startup()) is not None):
            encoder.release(3)
        if self.slice_tcp:
            current = self.clock()
            if current >= self.tcp_until or row.get('route_id') != 3:
                if self.repair_burst:
                    self.repair_burst.clear()
                if self.repair_budget:
                    self.repair_budget.new_path()
            self.tcp_until = current + 1.8 if row.get('route_id') == 3 else 0.
        if not (self.yield_repeats or self.repair_meter):
            return
        self.feedback_until = self.repeat_delay = 0.
        rtt = row.get('rtt_ms', 0)
        if row.get('route_id') == 3 and rtt >= 160:
            self.feedback_until = self.clock() + 1.8
            self.repeat_delay = min(rtt, 800) / 1000

    def reset_stats(self):
        self.sliced = 0
        self.small_candidates = self.small_spread = 0
        self.yielded = 0
        self.first_requests = self.repeat_requests = 0
        self.repeat_candidates = self.repeat_payload = 0
        self.peak = self.waits = self.frames = self.duplicates = 0
        self.pressure_skips = 0
        self.requests = self.misses = self.late = self.extended = self.peak_burst = 0
        self.longest = self.oversleep = self.frame_gap = 0.

    def snapshot(self):
        row = dict(send_gap_ms=round(self.frame_gap*1000, 1), sent_frames=self.frames,
                   paced_frames=self.frames if self.enabled else 0, max_frame_bytes=self.peak,
                   nack_requests=self.requests, history_misses=self.misses, nack_coalesced=self.duplicates,
                   nack_pressure_skips=self.pressure_skips, nack_age_128_511=self.late,
                   nack_age_512_1023=self.extended, max_burst_bytes=self.peak_burst,
                   pacing_waits=self.waits, max_pacing_ms=round(self.longest*1000, 2),
                   max_pacing_oversleep_ms=round(self.oversleep*1000, 2))
        if self.yield_repeats:
            row['nack_rtt_skips'] = self.yielded
            row['nack_rtt_guard_ms'] = (round(self.repeat_delay * 1000)
                                        if self.clock() < self.feedback_until else 0)
        if self.initial_route is not None:
            row.update(self.initial_route.snapshot())
        if self.repair_refs:
            row.update(self.repair_refs.snapshot())
        if self.repair_budget:
            row.update(self.repair_budget.snapshot())
        if self.repair_burst:
            row.update(self.repair_burst.snapshot())
        if self.repair_meter:
            # Counts refer to requests for a packet identity in the history,
            # never to delivered bytes or simulated alternate-arm throughput.
            row.update(repair_meter=1, repair_first=self.first_requests,
                       repair_repeats=self.repeat_requests, repair_candidates=self.repeat_candidates,
                       repair_payload=self.repeat_payload, repair_guard=int(self.yield_repeats))
        if self.rate_probe is not None:
            observed = self.rate_probe() if self.rate_probe else None
            row['rate_bound'] = int(observed is not None)
            row['rate_first_rtp'] = self.first_rtp_size
            if observed is not None:
                row.update(observed.snapshot())
        if self.slice_tcp:
            row['tcp_sliced_frames'] = self.sliced
            row['tcp_small_frames'] = self.small_candidates
            row['tcp_small_spread'] = self.small_spread
            row['initial_video_frames'] = min(50, self.initial_frames)
            row['initial_video_bytes'] = self.initial_bytes
            if self.startup and (encoder := self.startup()) is not None:
                row['relay_start_frames'] = encoder.frames
                row['relay_start_exit'] = encoder.reason
                row['relay_target_bps'] = encoder.target_bitrate
        if self.send_time:
            row.update(self.send_time.snapshot())
        if self.media_clock:
            row.update(self.media_clock.snapshot())
        if self.tx:
            for name, counters in self.tx.values():
                counters.snapshot(row, name)
        self.reset_stats()
        return row

    async def __call__(self, packet):
        # Exclude RTCP (including compound packets), audio, and RTX.
        if len(packet)>=12 and not 192<=packet[1]<=223 and packet[8:12]==self.ssrc:
            stamp = packet[4:8]
            if self.timestamp != stamp:
                if self.slice_tcp and self.initial_frames<=50:
                    self.initial_frames += 1
                self.timestamp, self.start, self.size, self.waited = stamp, self.clock(), 0, 0.
                if self.last_frame is not None:
                    self.frame_gap = max(self.frame_gap, self.start-self.last_frame)
                # Bound smoothing by time remaining before the next 50 Hz
                # frame. After a late frame do not build up another backlog.
                if self.smooth:
                    late = max(0., self.start-self.last_frame-.020) if self.last_frame is not None else 0.
                    self.span = max(0., (.011 if self.fine and self.packet_count>=24 else .008)-late)
                    # Pin the schedule at the start of this access unit. No
                    # carry-over credit, and no change on unknown/UDP paths.
                    self.slicing = (self.slice_tcp and self.start < self.tcp_until
                                    and self.packet_count >= 10 and late < .014)
                    # At 50 Hz, a 4 Mbps stream averages just 10 kB per
                    # frame. Many of those access units fall below the large
                    # frame threshold. Give the audio sender a chance to run
                    # between pairs, staying inside this frame's deadline.
                    small = (self.slice_tcp and self.start < self.tcp_until
                             and 3 <= self.packet_count < 10)
                    self.small_frame = self.small_tcp and small and late < self.packet_count * .001
                    self.small_candidates += int(small)
                    if self.small_frame:
                        self.span = self.packet_count * .001 - late
                    if self.slicing:
                        self.span = max(0., min(.014, self.packet_count*.00072)-late)
                        self.sliced += 1
                self.last_frame = self.start
                self.frames += 1
                self.index = self.burst = 0
                self.count = self.packet_count
            self.last_seq = int.from_bytes(packet[2:4], 'big')
            # Spread the *whole* access unit across at most 15 ms. Compute
            # each deadline from the frame start, so late wakeups don't add up.
            groups = min(9, (self.count+4)//5) if self.enabled else 0
            if self.smooth:
                groups = min(groups, 8 if self.fine else 5) if self.count >= 10 else 0
                if self.slicing:
                    groups = min(12, (self.count+2)//3)
                elif self.small_frame:
                    groups = (self.count+1)//2
            slot = self.index*groups//max(1,self.count)
            span = (self.span if self.slicing or self.small_frame else
                    min(self.span if self.smooth else .015, self.count*.00048))
            target = span*slot/max(1,groups-1)
            delay = target - (self.clock()-self.start)
            if delay > .0005 and self.index < self.count:
                before = self.clock()
                await self.sleep(delay)
                elapsed = self.clock()-before
                if self.small_frame and not self.waited:
                    self.small_spread += 1
                self.oversleep = max(self.oversleep,elapsed-delay)
                self.waited += elapsed
                self.longest = max(self.longest,self.waited)
                self.waits += 1
                self.burst = 0
                if self.send_time:
                    packet = self.send_time.after_wait(packet, elapsed)
            self.index += 1
            self.burst += len(packet)
            self.peak_burst = max(self.peak_burst,self.burst)
            self.size += len(packet)
            if self.slice_tcp and self.initial_frames<=50:
                self.initial_bytes += len(packet)
                if self.initial_frames == 1 and self.rate_probe and packet[1] & 0x80:
                    self.first_rtp_size = self.size
            self.peak = max(self.peak,self.size)
        if (not self.tx or len(packet) < 12 or packet[0] >> 6 != 2
                or 192 <= packet[1] <= 223 or packet[8:12] not in self.tx):
            return await self.send(packet)
        _, counters = self.tx[packet[8:12]]
        counters.begin(int.from_bytes(packet[2:4], 'big'))
        start = self.clock()
        try:
            result = await self.send(packet)
        except asyncio.CancelledError:
            counters.cancelled += 1
            raise
        except Exception:
            counters.errors += 1
            raise
        else:
            counters.completed += 1
            counters.size += len(packet)
            counters.sent += 1
            if counters.last is not None:
                counters.interval = max(counters.interval, start - counters.last)
            counters.last = start
            return result
        finally:
            counters.pending -= 1
            counters.peak = max(counters.peak, self.clock() - start)


def recover_video(self, pc, now, row):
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
