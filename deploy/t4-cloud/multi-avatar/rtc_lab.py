"""Isolated WebRTC loopback. Headless Edge and one disposable aiortc sender.

Use in a fresh terminal process only. No application, avatar, provider,
signalling URL, deployment credentials or live microphone is involved.
"""
import argparse
import asyncio
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from time import perf_counter
from unittest.mock import patch

import aiortc
from aiortc import codecs, rtcrtpsender, RTCPeerConnection, RTCConfiguration, RTCSessionDescription, RTCRtpSender
import av

HERE = Path(__file__).resolve().parent
# A copied lab can be nested under a different checkout. Pin its adjacent
# sender dependencies before rtc_clock_sender resolves its own source tree.
GATEWAY = HERE if (HERE/'rtc_transport.py').is_file() else HERE.parents[2]/'avatar-2d/experiments/qwen-realtime-v2'
sys.path.insert(0,str(GATEWAY))
from rtc_transport import PlayoutClock
from rtc_clock_sender import Card, Pace, Speech, material, VideoPacer
from rtc_display_audit import measure
from rtc_lab_turn import LOOP, LabTurn, finish_writes, only_loopback
from rtc_media_clock import join, metrics
from rtc_trial_link import serve_link
from rtc_trial_pressure import PressureConnector


CARD = 'a307863b3e361d1cfcdfbe5ef378806c682cd3db922fb8b295a20c084a027c05'
SHAPED = ('rate_only','stall_only','weak')
MODES = ('direct','udp','tcp') + SHAPED
CASE = ('smooth','slice')


class Grid(aiortc.VideoStreamTrack):
    """Use the exact same five-second silent calibration card for all cases."""
    def __init__(self, card):
        super().__init__()
        if hashlib.sha256(card.read_bytes()).hexdigest() != CARD:
            raise ValueError("Expected B4.31 test card")
        self.card = card
        self.pulse = Pace(0)
        self.frames = self.source()
        self.arrivals = []
        self.origin = None

    def source(self):
        while True:
            with av.open(str(self.card)) as media:
                stream = media.streams.video[0]
                stream.thread_count = 2
                count = 0
                for frame in media.decode(stream):
                    if (frame.width,frame.height,frame.format.name) != (1080,1920,'yuv420p'):
                        raise ValueError("Unexpected card")
                    count += 1
                    yield frame
                if count != 250:
                    raise ValueError("Incomplete grid")

    async def recv(self):
        i = await self.pulse.next()
        start = perf_counter()
        if self.origin is None:
            self.origin = start
        frame = next(self.frames)
        frame.pts = i*1800
        frame.time_base = Fraction(1,90000)
        self.arrivals.append([round(1e6*(start-self.origin)),round(1e6*(perf_counter()-start))])
        return frame

    def stop(self):
        super().stop()
        self.frames.close()


def route(sample):
    if (not sample.get('remoteLoop')
            or sample.get('protocol') != 'udp' or sample.get('ice') not in ('connected','completed')):
        raise ValueError("Unverified route")
    if sample.get('local') in ('host','prflx') and not sample.get('relay'):
        return 'direct'
    if sample.get('local') == 'relay' and sample.get('relay') in ('tcp','udp'):
        return sample['relay']
    raise ValueError("Unknown route")


@asynccontextmanager
async def shaper(relay, mode, flows):
    control = PressureConnector()
    control.select(65536)
    ready = asyncio.Event()
    with socket.socket() as reserve:
        reserve.bind((LOOP,0))
        port = reserve.getsockname()[1]
    task = asyncio.create_task(serve_link(LOOP,relay.port,port,ready,flows,
                                profile=mode,calibrated=True,measure=True,connector=control))
    try:
        await asyncio.wait_for(ready.wait(),3)
        yield port
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)


async def write(node, value):
    node.stdin.write((json.dumps(value)+'\n').encode())
    await node.stdin.drain()


async def read(node,timeout=25):
    raw = await asyncio.wait_for(node.stdout.readline(),timeout)
    if not raw:
        raise RuntimeError('receiver_closed')
    message = json.loads(raw)
    if 'error' in message:
        raise RuntimeError('receiver_timeout' if message['error']=='ice_or_media_timeout' else 'receiver_error')
    return message


@asynccontextmanager
async def receiver():
    env = os.environ.copy()
    cached = Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules'
    if (cached/'playwright').is_dir():
        env['NODE_PATH'] = str(cached)
    node = await asyncio.create_subprocess_exec('node',str(HERE/'rtc_lab_receiver.cjs'),
        stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL,
        limit=8*1024*1024,env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    completed = False
    try:
        yield node
        completed = True
    finally:
        node.stdin.close()
        try:
            await asyncio.wait_for(node.wait(),9)
        except asyncio.TimeoutError:
            node.kill()
            await node.wait()
        if completed and node.returncode:
            raise RuntimeError('receiver_exit')


def observe_sender(pc, video, arm, *, budget=""):
    # The deployed diagnostics enable the clock only in the TCP slice trial.
    # Attach the same read-only probe explicitly in both local conditions.
    VideoPacer.install(pc,video,smooth=True,fine=True,slice_tcp=arm=='slice',
                       coalesce=True,trace_sends=True,repair_budget=budget)
    pacer = pc.video_pacer
    pacer.media_clock = PlayoutClock()
    pacer.media_clock.attach(pacer,pc,video)
    if len(pacer.media_clock.sources)!=2 or pacer.slice_tcp!=(arm=='slice'):
        raise RuntimeError('missing_observer')


def lab_encoder_base():
    directory = HERE if (HERE/'encoder50.py').is_file() else HERE.parents[2]/'avatar-2d/experiments/presenter-50fps'
    sys.path.insert(0,str(directory))
    import encoder50
    from video_policy import adaptive_nvenc
    if (os.getenv('XIAOLIN_VIDEO_RATE') or os.getenv('XIAOLIN_VIDEO_ENCODER') or
            encoder50.configure()!='h264_nvenc'):
        raise ValueError("Fresh NVENC worker required")
    rtcrtpsender.RTP_HISTORY_SIZE = 512
    return adaptive_nvenc(codecs.H264Encoder,allow_network_trials=False)


def prepare_encoder():
    encoder = lab_encoder_base()()
    encoder.open_display()
    if encoder.target_bitrate != 8000000:
        raise RuntimeError("unexpected_rate")
    from rtc_transport import EncoderRates
    return EncoderRates(encoder)


async def release(pc, ice):
    """Only the trial ICE protocols. Drain between DTLS stop and socket close."""
    record = dict(checks=0,drained=0,polls=0)
    started = perf_counter()
    with ExitStack() as guards:
        for protocol in tuple(getattr(ice,'_protocols',())):
            async def close(p=protocol, original=protocol.close):
                record['checks'] += 1
                count = await finish_writes(p.transport)
                record['drained'] += int(count>0)
                record['polls'] += count
                return await original()
            guards.enter_context(patch.object(protocol,'close',close))
        await asyncio.wait_for(pc.close(),4)
    record['ms'] = round(1000*(perf_counter()-started),2)
    record['closed'] = pc.connectionState == 'closed'
    return record


async def run(args, debug, *, repair=None, sample_observer=None, decoded=False, clock_review=False, notice=None):
    if repair is not None:
        repair.validate(args)
    mode, arm = args.mode, args.arm
    expected = 'tcp' if mode in SHAPED else mode
    gap=getattr(args,'gap',None)
    condition=getattr(args,'condition',None)
    offset=getattr(args,'offset',None)
    direct=None
    settle=getattr(args,'settle',False)
    meter=getattr(args,'playout_meter',False)
    if meter and not (mode=='direct' and offset==0 and condition and gap in ('clean','cluster')
                      and not settle and args.duration==18):
        raise ValueError('Only the 18s receiver observation trial is permitted')
    if settle and not (mode=='direct' and offset==0 and gap and condition and args.duration==48):
        raise ValueError('Only the registered 48s direct recovery trial is permitted')
    if gap or condition or offset is not None:
        from rtc_gap_shape import GapRelay,PROFILES
        if (gap not in PROFILES or condition not in ('A','B') or
                not (mode=='udp' and offset is None or mode=='direct' and offset in (0,650)) or
                arm!='smooth' or args.profile or not args.card or args.duration!=(48 if settle else 18)):
            raise ValueError('Only the stand-alone 18s UDP experiment is permitted')
    if not 2 <= args.duration <= 100:
        raise ValueError("Trial out of range")
    debug['stage'] = 'material'
    if notice is not None:
        from rtc_notice_lab import arguments
        if (vars(args) != vars(arguments(notice)) or repair is not None
                or sample_observer is not None or decoded or clock_review):
            raise ValueError('Only the isolated silent notice trial')
        sound = bytes(32000)
    else:
        sound = material(args.clip)
    tap = False
    if decoded:
        from rtc_speech_lab import SpeechTrial
        if type(repair) is not SpeechTrial or sample_observer is not None:
            raise ValueError('Only registered speech trials')
        sound = repair.prepare(sound)
        tap = repair.observe
    grid = Grid(args.card) if args.card else Card(0)
    profile = None
    if args.profile:
        from rtc_lab_codec import Profile,verify_fixture,video_format
        if not args.card or not args.fixture or arm!='slice':
            raise ValueError('Profile comparisons require the registered sliced card')
        verify_fixture(args.fixture)
        profile = Profile(lab_encoder_base(),args.profile,args.variant)
    elif args.fixture or args.variant:
        raise ValueError('Missing profile')
    encoder = prepare_encoder() if args.card and profile is None else None
    flows, snapshots = [], []
    async with AsyncExitStack() as stack:
        relay = server = None
        if expected != 'direct':
            if repair is not None:
                relay = await stack.enter_async_context(repair.create(expected))
            else:
                relay = await stack.enter_async_context(GapRelay(gap) if gap else LabTurn(expected))
            debug['relay'] = relay.counts
            port = None
            if mode in SHAPED:
                port = await stack.enter_async_context(shaper(relay,mode,flows))
            server = relay.settings(port)
        node = await stack.enter_async_context(receiver())
        debug['stage'] = 'offer'
        await write(node,dict(server=server,duration=args.duration,
                              **({'notice':{k:notice[k] for k in ('arm','delay','policy') if k in notice}}
                                 if notice else {}),
                              **({'speech':True} if tap else {}),
                              fixture=str(args.fixture.resolve()) if profile else None,
                              gap=dict(schedule=gap,arm=condition,**({'meter':True} if meter else {})) if gap else None))
        if profile:
            debug['stage'] = 'decoder'
            certification = await read(node,timeout=60)
            debug['proof'] = certification.get('proof')
            if certification.get('verified') is not True:
                raise ValueError('Decoder precheck')
            stack.callback(profile.close)
            profile.start()
            await write(node,dict(ready=True))
            debug['stage'] = 'offer'
        offer = await read(node)
        if offer.get('allocated') is not (relay is not None):
            raise RuntimeError('allocation_mismatch')
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        audio = pc.addTrack(Speech(0,sound))
        video = pc.addTrack(grid)
        trx = next(t for t in pc.getTransceivers() if t.kind=='video')
        trx.setCodecPreferences([c for c in RTCRtpSender.getCapabilities('video').codecs if c.name in ('H264','rtx')])
        try:
            debug['stage'] = 'answer'
            if offer.get('type')!='offer' or 'a=candidate:' in offer['sdp']:
                raise ValueError("Unexpected offer")
            await pc.setRemoteDescription(RTCSessionDescription(sdp=offer['sdp'],type='offer'))
            if audio.transport is not video.transport:
                raise RuntimeError('bundle')
            if profile:
                encoder = await profile.bind(trx,offer['sdp'])
            elif encoder:
                if getattr(video,'_RTCRtpSender__encoder') is not None:
                    raise RuntimeError('busy_sender')
                setattr(video,'_RTCRtpSender__encoder',encoder)
            if repair is not None:
                repair.loss.bind(audio, video)
                repair.install(pc, video, observe_sender)
            else:
                observe_sender(pc,video,arm)
            with patch('aioice.ice.get_host_addresses',return_value=[LOOP]):
                await pc.setLocalDescription(await pc.createAnswer())
            sdp = pc.localDescription.sdp
            only_loopback(sdp)
            if profile:
                video_answer = video_format(sdp)
            if relay:
                relay.allow(sdp)
            debug['stage'] = 'ice'
            await write(node,dict(type='answer',sdp=sdp))
            pacer = pc.video_pacer
            first_pair = None
            debug['history'] = []
            while True:
                msg = await read(node)
                if 'result' in msg:
                    break
                path = msg['path']
                if repair is not None and not snapshots:
                    repair.loss.begin(perf_counter())
                if gap and relay and not snapshots:
                    relay.begin()
                debug['sample'] = len(snapshots)
                debug['history'].append(path)
                debug['stage'] = 'route'
                debug['observed'] = {k:path.get(k) for k in ('connected','remoteLoop','localLoop','protocol','local','relay','ice','dtls','nominated','state')}
                pair, = audio.transport.transport._connection._nominated.values()
                debug['peer_loop'] = pair.remote_addr[0] == LOOP
                debug['bound_loop'] = pair.local_addr[0] == LOOP
                if first_pair is None:
                    first_pair = pair
                if (pair is not first_pair or path.get('samePair') is not True
                        or pair.local_addr != only_loopback(sdp) or not debug['peer_loop']
                        or relay is not None and pair.remote_addr != relay.local):
                    raise ValueError('Wrong ICE endpoint')
                actual = route(path)
                if actual != expected:
                    raise RuntimeError('route_mismatch')
                if gap and relay is None and not snapshots:
                    from rtc_direct_hold import DirectHold
                    direct=DirectHold(pair,gap,offset)
                    direct.start()
                if path.get('connected') and path.get('nominated') is True:
                    pacer.observe_path({'route_id':{'direct':1,'udp':2,'tcp':3}[actual]})
                snapshot = {k:v for k,v in pacer.snapshot().items() if not k.endswith('_phase')}
                if encoder:
                    snapshot.update(encoder.snapshot())
                snapshots.append(snapshot)
                if sample_observer is not None:
                    sample_observer(path, snapshot, encoder)
                if repair is not None and len(snapshots) == args.duration + 1:
                    repair.end_sample()
                debug['stage'] = 'media'
            result = msg['result']
            if profile:
                result.update(proof=certification['proof'],video_answer=video_answer,
                              encoding=profile.evidence())
            debug['stage'] = 'clock'
            state = pacer.media_clock
            phase = {**state.snapshot(),**{'clock_'+k+'_phase':v for k,v in state.origins.items()}}
            frames = [dict(frame=n,presentation_ms=p,display_ms=t) for n,p,t,*_ in result['frames']]
            clock = result.pop('clock')
            try:
                result['joined'] = join(clock,[phase],frames)
                result['metrics'] = metrics(result['joined'],len(frames))
            except ValueError as exc:
                result['metrics'] = {'clock_result':'invalid','reason':str(exc)[:32]}
            if clock_review:
                # The ICE, playout and clock observations are already final.
                from rtc_clock_readings import keep
                result['clock_readings'] = keep(clock, phase)
            result['display'],_ = measure(result['trace'],frames)
            result.update(mode=mode,arm=arm,duration=args.duration,route=actual,
                          sender=snapshots,peer_loop=debug['peer_loop'],bound_loop=debug['bound_loop'],
                          encoder='nvenc' if args.card else 'preflight',
                          av=av.__version__,aiortc=aiortc.__version__,python=sys.version.split()[0],
                          arrivals=getattr(grid,'arrivals',[]))
            debug['stage'] = 'close'
            debug['capture'] = result
        finally:
            try:
                try:
                    if direct:
                        direct.stop()
                finally:
                    closed = await release(pc,audio.transport.transport._connection)
            finally:
                if hasattr(pc,'video_pacer'):
                    pc.video_pacer.detach(pc)
                grid.stop()
        result['release'] = closed
        await write(node,{})
        if tap:
            receipt = await read(node)
            if set(receipt) != {'decoded'}:
                raise ValueError('Missing speech evidence')
            result['decoded'] = receipt['decoded']
    if direct:
        result['holds'],result['egress']=direct.report()
    if relay:
        result['turn'] = relay.counts
        if gap:
            result['holds'] = relay.queue.report()
    if repair is not None:
        result["repair"] = repair.report()
    if mode in SHAPED:
        flow, = flows
        result['link'] = flow.wire.snapshot(flow.pauses)
        result['link'].pop('port')
        result['pressure'] = flow.pressure
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('clip',type=Path)
    parser.add_argument('mode',choices=MODES)
    parser.add_argument('arm',choices=CASE)
    parser.add_argument('--duration',type=int,default=4)
    parser.add_argument('--card',type=Path)
    parser.add_argument('--profile',choices=('baseline','fallback','main'))
    parser.add_argument('--fixture',type=Path)
    parser.add_argument('--variant')
    parser.add_argument('--gap',choices=('clean','once','cluster','spaced'))
    parser.add_argument('--condition',choices=('A','B'))
    parser.add_argument('--offset',type=int,choices=(0,650))
    parser.add_argument('--settle',action='store_true')
    parser.add_argument('--playout-meter',action='store_true')
    args = parser.parse_args()
    debug = {}
    try:
        result = asyncio.run(run(args,debug))
    except Exception as exc:
        import traceback
        if type(exc) is TimeoutError:
            debug['drain_timeout'] = str(exc)=='Trial datagram did not drain'
        debug.update(error=type(exc).__name__,
                     where=[f'{Path(f.filename).name}#{f.lineno}' for f in traceback.extract_tb(exc.__traceback__)[-5:]])
        print(json.dumps(debug),flush=True)
        sys.exit(1)
    print(json.dumps(result,separators=(',',':'),allow_nan=False),flush=True)


if __name__=='__main__':
    main()
