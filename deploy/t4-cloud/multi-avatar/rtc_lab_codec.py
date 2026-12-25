"""Opt-in in-process H.264 lab profiles. No global registry, application or URL."""
import asyncio
from collections import Counter
import hashlib
from pathlib import Path

from rtc_grid_variants import options, prepare


FIXTURE = '349d492ce42352e408cf1038d64a1646c8c6b0ad07fde6d8118eba18199ebd4d'
PROFILES = ('baseline','fallback','main')


def verify_fixture(fixture):
    path = Path(fixture)
    if (path.name!='fixture.json' or path.is_symlink() or not path.is_file() or
            path.stat().st_size!=5650653 or hashlib.sha256(path.read_bytes()).hexdigest()!=FIXTURE):
        raise ValueError('Expected the B4.17 synthetic decoder fixture')


def video_format(answer):
    """Use negotiated PT/RTX and the answer profile. Never return the SDP."""
    from aiortc.sdp import SessionDescription
    video, = [m for m in SessionDescription.parse(answer).media if m.kind=='video']
    codec = video.rtp.codecs[0]
    if (codec.mimeType.lower()!='video/h264' or codec.clockRate!=90000 or
            str(codec.parameters.get('packetization-mode'))!='1'):
        raise ValueError('Unexpected answer')
    rtx, = [c for c in video.rtp.codecs if c.mimeType.lower()=='video/rtx'
            and c.clockRate==90000 and c.parameters.get('apt')==codec.payloadType]
    if not all(96<=pt<=127 for pt in (codec.payloadType,rtx.payloadType)):
        raise ValueError('Invalid RTP payload types')
    return dict(pt=codec.payloadType,rtx=rtx.payloadType,
                profile=codec.parameters['profile-level-id'].lower())


class Profile:
    """Use the original preparation/offer guards, with the local test factory only."""
    def __init__(self,base,case,variant=None):
        from video_policy import VideoPreparation,MainPreparation,main_encoder
        if case not in PROFILES or variant is not None and case!='main':
            raise ValueError('Unknown trial')
        if variant is not None:
            options(variant)
        self.case,self.variant = case,variant
        self.counts = Counter()
        self.special = None
        if case!='baseline':
            self.special = MainPreparation(self.counts)
            self.special._open = lambda: (main_encoder(base) if variant is None else prepare(base,variant))
        self.normal = VideoPreparation(self.counts)

        def ordinary():
            instance = base()
            instance.open_display()
            return instance
        self.normal._open = ordinary

    def start(self):
        if self.special:
            self.special.start(asyncio.create_task)
        if self.case!='main':
            self.normal.start(asyncio.create_task)

    def close(self):
        if self.special:
            self.special.discard()
        self.normal.discard()

    async def bind(self,trx,offer):
        from rtc_transport import EncoderRates
        if self.special:
            await self.special.bind_trial(trx,offer,approved=self.case=='main')
            if self.special.reason!=('bound' if self.case=='main' else 'client'):
                # A failed qualification is NOT an observation of the candidate.
                raise RuntimeError('Unqualified Main setup')
        if self.case!='main':
            await self.normal.bind(trx)
        slot = self.normal.SLOT
        bound = self.special if self.case=='main' else self.normal
        inner = bound.bound() if bound.bound else None
        if (inner is None or inner is not getattr(trx.sender,slot,None)
                or self.counts['encoder_bound']!=1):
            raise RuntimeError('Encoder not bound')
        # Keep the exact negotiated encoder. Wrap only for the same read-only
        # observation that both ordinary loopback arms already use.
        meter = EncoderRates(inner)
        setattr(trx.sender,slot,meter)
        return meter

    def evidence(self):
        return dict(case=self.case,variant=self.variant,
                    trial=self.special.summary() if self.special else None,
                    binds=self.counts['encoder_bound'])
