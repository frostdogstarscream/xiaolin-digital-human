"""Local loopback only, authorized speech clip, synthetic numbered frames, no mic."""
import asyncio
import hashlib
import json
import sys
import time
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch
from aiortc import AudioStreamTrack, VideoStreamTrack, RTCConfiguration, RTCPeerConnection, RTCSessionDescription, RTCRtpSender
from av import AudioFrame, VideoFrame
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[3]/"avatar-2d/experiments/qwen-realtime-v2"))
from rtc_transport import VideoPacer


def material(filename):
    raw=Path(filename).read_bytes()
    if hashlib.sha256(raw).hexdigest()!="e225caad1e191c604f15eeee6508c549d7dcf116ee9466e8859c1fbb7c624fba":
        raise ValueError("Unrecognized trial clip")
    return raw


class Pace:
    def __init__(self,offset):
        self.delay=offset
        self.start=None
        self.index=0
    async def next(self):
        if self.start is None:
            self.start=time.monotonic()+self.delay
        now=self.index
        self.index+=1
        await asyncio.sleep(max(0,self.start+now*.02-time.monotonic()))
        return now


class Speech(AudioStreamTrack):
    def __init__(self,offset,raw):
        super().__init__()
        self.pulse=Pace(offset)
        self.raw=raw
    async def recv(self):
        i=await self.pulse.next()
        pos=640*i%len(self.raw)
        f=AudioFrame(format='s16',layout='mono',samples=320)
        f.planes[0].update((self.raw[pos:]+self.raw[:640])[:640])
        f.sample_rate=16000
        f.pts=i*320
        f.time_base=Fraction(1,16000)
        return f


class Card(VideoStreamTrack):
    def __init__(self,offset):
        super().__init__()
        self.pulse=Pace(offset)
    async def recv(self):
        i=await self.pulse.next()
        data=np.empty((96,192,3),np.uint8)
        for bit in range(12):
            data[:,bit*16:(bit+1)*16]=230 if (i>>bit)&1 else 20
        f=VideoFrame.from_ndarray(data,format='rgb24')
        f.pts=i*1800
        f.time_base=Fraction(1,90000)
        return f


async def run():
    raw=material(sys.argv[1])
    delay=int(sys.argv[2])/1000
    if abs(delay)>.3:
        raise ValueError("Invalid offset")
    offer=json.loads(await asyncio.to_thread(input))
    pc=RTCPeerConnection(RTCConfiguration(iceServers=[]))
    audio=pc.addTrack(Speech(max(0,-delay),raw))
    video=pc.addTrack(Card(max(0,delay)))
    trx=next(t for t in pc.getTransceivers()if t.kind=='video')
    trx.setCodecPreferences([c for c in RTCRtpSender.getCapabilities("video").codecs if c.name in ("H264","rtx")])
    try:
        lines=[s for s in offer['sdp'].splitlines() if not s.startswith(('a=candidate:','a=end-of-candidates'))]
        await pc.setRemoteDescription(RTCSessionDescription(sdp='\r\n'.join(lines)+'\r\n',type='offer'))
        assert audio.transport is video.transport
        VideoPacer.install(pc, video, smooth=True, fine=True, slice_tcp=True, media_clock=True)
        with patch('aioice.ice.get_host_addresses',return_value=['127.0.0.1']):
            await pc.setLocalDescription(await pc.createAnswer())
        sdp=pc.localDescription.sdp
        if {s.split()[4] for s in sdp.splitlines() if s.startswith('a=candidate:')}!={'127.0.0.1'}:
            raise ValueError("Loopback required")
        print(json.dumps(dict(type='answer',sdp=sdp)),flush=True)
        await asyncio.wait_for(asyncio.to_thread(input),15)
        state=pc.video_pacer.media_clock
        phase={**state.snapshot(),**{'clock_'+k+'_phase':v for k,v in state.origins.items()}}
        print(json.dumps(dict(phase=phase,status=pc.connectionState)),flush=True)
    finally:
        await pc.close()
        if hasattr(pc,'video_pacer'): pc.video_pacer.detach(pc)


if __name__=='__main__':
    asyncio.run(run())
