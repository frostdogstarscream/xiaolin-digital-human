"""Select H.264 bitrate handling independently from the gateway and audio pipeline."""
import asyncio
from ipaddress import IPv4Address
import os
import weakref
from pathlib import Path


def cloud_bundle_host(*, peizong):
    """Only the dedicated kiosk behind the public 1:1 NAT supports this shortcut."""
    host, private = os.getenv("XIAOLIN_TURN_HOST"), os.getenv("XIAOLIN_BIND_IP")
    if (peizong and host and private and host != private
            and os.getenv("PEIZONG_LOCAL_TURN") == "1"
            and os.getenv("PEIZONG_BUNDLE_ICE", "1") == "1"):
        return host
    return None


def public_bundle_offer(sdp, relay_host, *, direct_trial=False):
    """Skip non-routable mDNS lookups only on the proven, shared audio transport.

    aiortc discards the second transport's candidates when bundling. Never
    infer fallback coverage from a relay in another media section. Leave
    local-only, half-trickle and unusual SDP intact for rtc_compat.
    """
    if not relay_host:
        return sdp
    lines = sdp.splitlines(keepends=True)
    group, mids, media = [], [], []
    remove, routes = set(), set()
    for n, line in enumerate(lines):
        if line.startswith("a=group:BUNDLE "):
            group.extend(line.split()[1:])
        elif line.startswith("m="):
            media.append(line.split()[0][2:])
        elif line.startswith("a=mid:"):
            mids.append(line[6:].strip())
        elif line.startswith("a=candidate:"):
            if len(media) != 1:
                return sdp
            fields = line.split()
            if (len(fields) < 8 or fields[1] != "1" or fields[2].lower() != "udp"
                    or fields[6] != "typ"):
                continue
            host, kind = fields[4], fields[7]
            if kind == "host" and host.lower().rstrip(".").endswith(".local"):
                remove.add(n)
                continue
            if kind not in ("srflx", "relay") or (kind == "relay" and host != relay_host):
                continue
            try:
                ip = IPv4Address(host)
                if ip.is_global and not ip.is_multicast and 0 < int(fields[5]) <= 65535:
                    routes.add(kind)
            except ValueError:
                continue
    # In the mapped B3 direct tier there is deliberately no relay in
    # this offer. The next attempt will use a distinct TURN-only peer.
    direct = direct_trial and routes == {"srflx"} and " typ relay" not in sdp
    if (not remove or (not direct and routes != {"srflx", "relay"}) or media != ["audio", "video"]
            or len(set(mids)) != 2 or len(mids) != 2 or mids != group):
        return sdp
    return "".join(line for n, line in enumerate(lines) if n not in remove)


def configure_history(sender_module, *, peizong):
    """Choose the aiortc ring once, before creating any peer in this process.

    At 12 Mbit/s, 128 video packets can be less than a single feedback RTT.
    A larger retransmission history retains copies, without delaying playout.
    """
    if peizong:
        size = 512 if os.getenv("PEIZONG_RTP_HISTORY", "512") == "512" else 128
    elif os.getenv("XIAOLIN_RTP_HISTORY") == "512":
        size = 512
    else:
        return getattr(sender_module, "RTP_HISTORY_SIZE", None)
    if getattr(sender_module, "RTP_HISTORY_SIZE", None) in (128, 512):
        sender_module.RTP_HISTORY_SIZE = size
    return getattr(sender_module, "RTP_HISTORY_SIZE", None)


def reuse_nvenc(backend, encoder, *, peizong, xiaolin_only):
    if backend != "wav2lip" or encoder != "h264_nvenc":
        return False
    if peizong:
        return os.getenv("PEIZONG_NVENC_REUSE", "1") == "1"
    return xiaolin_only and os.getenv("XIAOLIN_NVENC_REUSE", "1") == "1"


class VideoPreparation:
    """One unused encoder per connecting display. No dummy frame, PTS or cross-client pool."""

    SLOT = "_RTCRtpSender__encoder"

    def __init__(self, counts):
        self.counts = counts
        self.pending = self.encoder = self.bound = None
        self.finished = False

    @staticmethod
    def _open():
        from aiortc import codecs
        encoder = codecs.H264Encoder()
        encoder.open_display()
        return encoder

    async def _prepare(self):
        try:
            encoder = await asyncio.wait_for(asyncio.to_thread(self._open), timeout=1.5)
        except Exception:
            self.counts["encoder_open_fallback"] += 1
            return
        if not self.finished:
            self.encoder = encoder
            self.counts["encoder_prepared"] += 1

    def start(self, background):
        if self.pending is None and not self.finished:
            self.pending = background(self._prepare())

    def discard(self):
        self.finished = True
        self.encoder = None
        if self.pending and not self.pending.done():
            self.pending.cancel()
        self.pending = None

    async def bind(self, video, *, wrap=None):
        """Use only aiortc's existing, empty H.264 slot before sender.send()."""
        if self.pending is None:
            return
        try:
            sender = video.sender
            negotiated = getattr(video, "_codecs", ())
            if not negotiated or negotiated[0].mimeType.lower() != "video/h264":
                return
            # Never hold up SDP indefinitely or replace an existing encoder.
            await asyncio.wait((self.pending,), timeout=.25)
            if self.encoder is None or getattr(sender, self.SLOT, False) is not None:
                return
            if getattr(sender, "_RTCRtpSender__started", None) is not False:
                return
            try:
                encoder = self.encoder if wrap is None else wrap(self.encoder)
                self.bound = weakref.ref(encoder)
                setattr(sender, self.SLOT, encoder)
            except (AttributeError, TypeError):
                self.bound = None
                return
            self.counts["encoder_bound"] += 1
        finally:
            self.discard()

    def release_unused(self, sender):
        # aiortc clears the encoder in _run_rtp. If ICE never connected,
        # the loop never ran and the sender can still hold a hardware session.
        if self.bound is None or getattr(sender, "_RTCRtpSender__started", True):
            return
        encoder = self.bound()
        if encoder is not None and getattr(sender, self.SLOT, None) is encoder:
            setattr(sender, self.SLOT, None)
            self.bound = None


def main_encoder(base):
    """One trial encoder. A re-open after REMB must preserve the negotiated profile."""
    class MainEncoder(base):
        sequence_headers = 0
        main_failures = 0

        def _new_codec(self, width, height):
            ctx = super()._new_codec(width, height)
            opts = ctx.options
            if ((width,height) != (1080,1920) or ctx.gop_size != 100 or
                    not all(opts.get(k) == desired for k,desired in
                            {'preset':'p4','tune':'ull','bf':'0','profile':'baseline','level':'4.2',
                             'rc':'cbr','rc-lookahead':'0','delay':'0'}.items())):
                raise ValueError('Expected original zero-delay NVENC configuration')
            ctx.profile = 'Main'
            ctx.options = {**opts, 'profile':'main'}
            return ctx

        @base.target_bitrate.setter
        def target_bitrate(self, value):
            # Keep congestion feedback, only cap the top of the trial range.
            base.target_bitrate.fset(self, min(6_800_000,value))

        def _encode_frame(self, frame, force_keyframe):
            # Only inspect the parameter set header. Never retain the bitstream.
            for nal in super()._encode_frame(frame, force_keyframe):
                kind = nal[0] & 31
                if kind == 7:
                    if len(nal)<4 or nal[1]!=77 or nal[3]!=42:
                        self.main_failures += 1
                        raise ValueError('Unexpected H264 trial sequence parameters')
                    self.sequence_headers += 1
                elif kind in (1,5) and not self.sequence_headers:
                    self.main_failures += 1
                    raise ValueError('Missing H264 trial sequence parameters')
                yield nal

    encoder = MainEncoder()
    if encoder.target_bitrate != 8_000_000:
        raise ValueError('Expected unmodified video target')
    encoder.target_bitrate = 6_800_000
    encoder.open_display()
    if (encoder.codec.bit_rate != 6_800_000 or 'profile' in encoder.codec.options):
        raise ValueError('Unapplied encoder options')
    return encoder


def main_codecs(video, sdp):
    """Match an explicitly verified recipient without editing global aiortc CODECS."""
    from aiortc.sdp import SessionDescription
    from aiortc.rtcpeerconnection import find_common_codecs
    from copy import deepcopy

    current = getattr(video,'_codecs',None)
    if (not current or current[0].mimeType.lower()!='video/h264' or
            current[0].parameters.get('profile-level-id','').lower() not in ('42002a','42e02a')):
        return None
    media = [m for m in SessionDescription.parse(sdp).media if m.kind=='video']
    if len(media)!=1 or media[0].port==0 or media[0].direction!='recvonly':
        return None
    remote = media[0].rtp.codecs
    ids = [c.payloadType for c in remote]
    if len(set(ids)) != len(ids):
        return None
    offers = [c for c in remote if c.mimeType.lower()=='video/h264' and c.clockRate==90000
              and c.parameters.get('profile-level-id','').lower() in ('4d001f','4d002a')
              and str(c.parameters.get('packetization-mode'))=='1'
              and str(c.parameters.get('level-asymmetry-allowed'))=='1']
    if len(offers)!=1:
        return None
    offer = offers[0]
    repairs = [c for c in remote if c.mimeType.lower()=='video/rtx' and c.clockRate==90000
               and c.parameters.get('apt')==offer.payloadType]
    if len(repairs)!=1 or any(c.payloadType not in range(96,128) for c in offers+repairs):
        return None
    local = deepcopy(current[0])
    local.parameters = {'packetization-mode':'1','level-asymmetry-allowed':'1','profile-level-id':'4d002a'}
    matched = find_common_codecs([local],offers+repairs)
    if (len(matched)!=2 or matched[0].payloadType!=offer.payloadType or
            matched[1].parameters.get('apt')!=offer.payloadType or
            not {fb.parameter for fb in matched[0].rtcpFeedback if fb.type=='nack'} >= {None,'pli'}):
        return None
    return matched


class MainPreparation(VideoPreparation):
    """Opt-in per-session Main 4.2, with ordinary lazy Baseline on any failed prerequisite."""
    def __init__(self,counts):
        super().__init__(counts)
        self.reason = 'pending'
        self.confirmed = False

    @staticmethod
    def _open():
        from aiortc import codecs
        return main_encoder(codecs.H264Encoder)

    async def bind(self, video, *, wrap=None):
        # The normal offer path must never attach a speculative Main encoder.
        self.discard()

    async def bind_trial(self, video, sdp, approved):
        if not approved:
            self.reason = 'client'
            self.discard()
            return
        try:
            selected = main_codecs(video,sdp)
        except (AttributeError,IndexError,TypeError,ValueError,AssertionError,ImportError):
            selected = None
        if not selected:
            self.reason = 'format'
            self.discard()
            return
        # Bind first while the original transceiver is H264. There is no await
        # between verifying the sender slot and selecting the exact Main pair.
        await super().bind(video)
        encoder = self.bound() if self.bound else None
        if encoder is None or getattr(video.sender,self.SLOT,None) is not encoder:
            self.reason = 'encoder'
            return
        try:
            video._codecs = selected
        except (AttributeError,TypeError):
            self.release_unused(video.sender)
            self.reason = 'unsupported'
            return
        self.reason = 'bound'

    def summary(self):
        encoder = self.bound() if self.bound else None
        return dict(status=self.reason, headers=getattr(encoder,'sequence_headers',0),
                    failures=getattr(encoder,'main_failures',0),
                    target=getattr(encoder,'target_bitrate',None))


def adaptive_nvenc(base, *, allow_network_trials=True):
    """Reuse the open NVENC session for bitrate-only feedback on the T4."""
    # Explicit presets, kb/s and kbit VBV. Unknown marker values preserve the original encoder.
    profiles={b'network-idr':(1050,210),b'network-idr-1500':(1500,240),
              b'network-idr-1800':(1800,288),b'network-idr-2200':(2200,352),
              b'network-bounded':(1800,216)}
    def network_trial():
        if not allow_network_trials:return False
        root=Path('/formal')
        marker=root/'.validating'
        try:
            return (marker.is_file() and not marker.is_symlink()
                    and (root/'verified.json').is_file() and not (root/'activated.json').exists()
                    and profiles.get(marker.read_bytes(),False))
        except OSError:
            return False

    class AdaptiveEncoder(base):
        _network_trial=None

        def _trial_frame(self,frame,force_keyframe):
            # A keyframe request is a recovery signal, not a bandwidth estimate.
            # Never suppress it. Back off only on repeated requests within one
            # second and restore the full profile after two seconds of stability.
            from fractions import Fraction
            import av
            ctx=self.codec
            bounded=self._network_trial==(1800,216)
            if ctx is None or (ctx.width,ctx.height)!=(frame.width,frame.height):
                ctx=av.CodecContext.create('h264_nvenc','w')
                ctx.width,ctx.height=frame.width,frame.height
                ctx.framerate=Fraction(50)
                ctx.time_base=Fraction(1,90000)
                ctx.pix_fmt='yuv420p'
                ctx.profile='Baseline'
                ctx.gop_size=40 if bounded else 50
                self._recover_frames=0
                self._keyframe_window=0
                self._fixed_rate=False
                rate,buf=self._network_trial
                ctx.bit_rate=rate*1000
                ctx.options={'preset':'p4','tune':'ull','profile':'baseline','level':'4.2',
                             'rc':'cbr','zerolatency':'1','bf':'0','delay':'0','rc-lookahead':'0',
                             'forced-idr':'1','bufsize':f'{buf}k','maxrate':f'{rate}k'}
                self.codec=ctx
            elif bounded and not self._fixed_rate:
                if force_keyframe:
                    if self._keyframe_window:self._recover_frames=100
                    self._keyframe_window=50
                elif self._keyframe_window:self._keyframe_window-=1
                desired=1650000 if self._recover_frames else 1800000
                if self._recover_frames:self._recover_frames-=1
                if ctx.bit_rate!=desired:
                    try:ctx.bit_rate=desired
                    except (AttributeError,ValueError,RuntimeError,OverflowError):
                        self._fixed_rate=True
            frame.pict_type=av.video.frame.PictureType.I if force_keyframe else av.video.frame.PictureType.NONE
            data=b''.join(bytes(packet) for packet in ctx.encode(frame))
            if data:yield from self._split_bitstream(data)

        def _encode_frame(self,frame,force_keyframe):
            # Opt in only on a fresh stream. Never carry the test codec into activation.
            if self._network_trial is None:
                self._network_trial=network_trial()
            elif self._network_trial and network_trial()!=self._network_trial:
                self._network_trial=False
                self.codec=None
                self.buffer_data=b''
                self.buffer_pts=None
                force_keyframe=True
            if self._network_trial:
                yield from self._trial_frame(frame,force_keyframe)
                return
            ctx=self.codec
            if (ctx is not None and ctx.width==frame.width and ctx.height==frame.height
                    and ctx.bit_rate and abs(self.target_bitrate-ctx.bit_rate)>ctx.bit_rate*.1):
                try:
                    ctx.bit_rate=self.target_bitrate
                except (AttributeError,ValueError,RuntimeError,OverflowError):
                    # The existing adapter will re-open an incompatible codec.
                    pass
            yield from super()._encode_frame(frame,force_keyframe)
    return AdaptiveEncoder
