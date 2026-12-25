"""Exercise the real JS policy with successive ICE peers, on IPv4 loopback only."""
import argparse
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from aioice import stun
from aiortc import RTCPeerConnection, RTCRtpSender, RTCConfiguration, RTCSessionDescription
from rtc_lab import (Card, Grid, Speech, lab_encoder_base, material, read, write, release, route,
                     observe_sender)
from rtc_lab_turn import LabTurn, LOOP, Endpoint, only_loopback
from rtc_lab_audit import path_check,require
from rtc_route_audit import SCENARIOS
from rtc_transport import EncoderRates


@asynccontextmanager
async def browser(driver=None):
    import subprocess
    env = os.environ.copy()
    modules = Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules'
    if (modules/'playwright').is_dir():
        env['NODE_PATH'] = str(modules)
    if sys.platform=='win32' and isinstance(asyncio.get_running_loop(),asyncio.SelectorEventLoop):
        from rtc_loop_worker import browser as selector_browser
        async with selector_browser(driver or Path(__file__).with_suffix('.cjs'),env) as node:
            yield node
        return
    node = await asyncio.create_subprocess_exec('node',str(driver or Path(__file__).with_suffix('.cjs')),
        stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL,
        limit=8*1024*1024,env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    try:
        yield node
    finally:
        node.stdin.close()
        try:
            await asyncio.wait_for(node.wait(),10)
        except asyncio.TimeoutError:
            node.kill()
            await node.wait()
    require(node.returncode==0,'browser')


async def request(node,action,**data):
    if hasattr(node,'request'):
        return await node.request(dict(action=action,**data))
    await write(node,dict(action=action,**data))
    return await read(node)


@asynccontextmanager
async def blackhole():
    """Count and discard binding requests to a reserved local socket. Never forward."""
    seen = dict(attempts=0)
    def drop(data,addr):
        if addr[0]==LOOP and len(data)>=20:
            seen['attempts'] += 1
    sock,_ = await asyncio.get_running_loop().create_datagram_endpoint(lambda:Endpoint(drop),local_addr=(LOOP,0))
    try:
        yield sock.get_extra_info('sockname')[1],seen
    finally:
        sock.close()


def substitute(sdp,port):
    # Only replace a previously checked loopback candidate, never an arbitrary host.
    only_loopback(sdp)
    if type(port) is not int or not 1024<=port<=65535:
        raise ValueError('port')
    lines = sdp.split('\r\n')
    for i,line in enumerate(lines):
        if line.startswith('a=candidate:'):
            tokens = line.split()
            tokens[5] = str(port)
            lines[i] = ' '.join(tokens)
    result = '\r\n'.join(lines)
    require(only_loopback(result)==(LOOP,port),'sink')
    return result


class RouteRelay(LabTurn):
    """Bound teardown of our disposable relay after both media peers are closed."""
    async def __aexit__(self,*exc):
        writer=self.client
        task=asyncio.create_task(super().__aexit__(*exc))
        try:
            await asyncio.wait_for(asyncio.shield(task),4)
        except (asyncio.TimeoutError,asyncio.CancelledError):
            # Only a writer accepted on this loopback server. A late or hung
            # drain must invalidate this leg, never leak into a new connection.
            self.counts['close_timeout']=1
            if writer:
                writer.transport.abort()
            if self.server:
                self.server.close()
            for sock in (self.front,self.peer):
                if sock:
                    sock.close()
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
            raise


class Reflector(LabTurn):
    """A disposable mapping on our own second socket, modelling a STUN response.

    It never forwards media. A subsequent independent peer must prove direct
    connectivity. Both the binding source and mapped address are loopback.
    """
    def __init__(self):
        super().__init__('udp')
        self.bindings = 0

    def _handle(self,msg,address):
        if (msg.message_class==stun.Class.REQUEST and msg.message_method==stun.Method.BINDING
                and address[0]==self.local[0]==LOOP):
            self.bindings += 1
            self._send(bytes(stun.Message(stun.Method.BINDING,stun.Class.RESPONSE,
                                         msg.transaction_id,{'XOR-MAPPED-ADDRESS':self.local})),address)


async def probe(node,label):
    async with LabTurn('udp') as server,Reflector() as st:
        result = await request(node,'probe',udp=server.settings(),
                    stun=st.port if label in ('cooldown','recovered','direct','busy') else None,
                    busy=label=='busy',interrupt=label=='interrupt',
                    advance=90000 if label=='recovered' else 30000)
        return dict(label=label,bindings=st.bindings,allocations=server.counts['allocations'],
                    media=server.counts['outbound']+server.counts['inbound'],**result)


async def connect(node,entry,record,sound,card,base,probe_fn=probe,*,monitor=None):
    async with AsyncExitStack() as stack:
        udp = await stack.enter_async_context(RouteRelay('udp'))
        tcp = await stack.enter_async_context(RouteRelay('tcp'))
        record['stage']='choose'
        offer = await request(node,'choose',attempt=entry.attempt,control=entry.control,
                              pin=entry.pin,udp=udp.settings(),tcp=tcp.settings())
        sdp = offer.pop('sdp')
        record.update(offer)
        selected = ('direct','udp','tcp')[offer['tier']]
        require(selected==entry.tier and offer['attempt']==entry.attempt and
                offer['relay'] is (selected!='direct') and 'a=candidate:' not in sdp,'choice')
        relay = {'direct':None,'udp':udp,'tcp':tcp}[selected]
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        track = Grid(card) if card else Card(0)
        audio = pc.addTrack(Speech(0,sound))
        video = pc.addTrack(track)
        transceiver = next(t for t in pc.getTransceivers() if t.kind=='video')
        try:
            record['stage']='answer'
            transceiver.setCodecPreferences([c for c in RTCRtpSender.getCapabilities('video').codecs
                                             if c.name in ('H264','rtx')])
            await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp,type='offer'))
            require(audio.transport is video.transport,'bundle')
            if base and not entry.block:
                encoder = base()
                encoder.open_display()
                encoder = EncoderRates(encoder)
                setattr(video,'_RTCRtpSender__encoder',encoder)
            observe_sender(pc,video,'slice')
            with patch('aioice.ice.get_host_addresses',return_value=[LOOP]):
                await pc.setLocalDescription(await pc.createAnswer())
            answer = pc.localDescription.sdp
            only_loopback(answer)
            if entry.block:
                port,sink = await stack.enter_async_context(blackhole())
                answer = substitute(answer,port)
                record['sink']=sink
            if relay:
                relay.allow(answer)
                record['turn']=relay.counts
            if monitor is not None:
                stack.enter_context(monitor(record,relay,audio,video))
            record['stage']='establish'
            state = record['connect'] = await request(node,'answer',sdp=answer)
            if entry.block:
                require(state['first'] is None and state['state']!='connected' and
                        record['sink']['attempts']>0,'blocked')
            else:
                require(state['state']=='connected' and state['first'] is not None,'playback')
                record['stage']='receive'
                record['samples']=[]
                first_pair=None
                async def sample():
                    nonlocal first_pair
                    observation = await request(node,'read')
                    record['samples'].append(observation)
                    pair, = audio.transport.transport._connection._nominated.values()
                    if first_pair is None:
                        first_pair=pair
                    require(pair is first_pair and pair.remote_addr[0]==LOOP and pair.local_addr==only_loopback(answer)
                            and (not relay or pair.remote_addr==relay.local),'socket')
                    require(route(observation)==selected,'path')
                    if observation['connected'] and observation['nominated'] is True:
                        pc.video_pacer.observe_path({'route_id':offer['tier']+1})
                    record.update(route=selected,status=observation['status'],peer_loop=True,bound_loop=True)
                await sample()
                record['stage']='probe'
                record['probes']=[]
                for label in entry.probes:
                    record['probes'].append(await probe_fn(node,label))
                    await sample()
                for _ in range(3):
                    await asyncio.sleep(1)
                    await sample()
                if base:
                    record['rates']=encoder.snapshot()
                record['checking']=path_check(record,selected)
                before,after=record['samples'][0],record['samples'][-1]
                require(after['video']['decoded']>before['video']['decoded'] and
                        after['audio']['received']>before['audio']['received'] and
                        after['frames']>before['frames'],'progress')
            record['stage']='close'
        finally:
            try:
                record['release']=await release(pc,audio.transport.transport._connection)
            finally:
                if hasattr(pc,'video_pacer'):
                    pc.video_pacer.detach(pc)
                track.stop()
        record['client_closed']=(await request(node,'end'))['closed']
        record['spare']=sum(item.counts['allocations'] for item in (udp,tcp) if item is not relay)
        record['stage']='relay_close'
    record['stage']='done'


async def execute(args,result):
    base=lab_encoder_base() if args.card else None
    sound=material(args.clip)
    async with browser() as node:
        await request(node,'start')
        for step in SCENARIOS[args.scenario]:
            state=dict(expected=step.tier,blocked=step.block)
            result['legs'].append(state)
            started=asyncio.get_running_loop().time()
            try:
                await connect(node,step,state,sound,args.card,base)
            finally:
                state['elapsed']=round(1000*(asyncio.get_running_loop().time()-started))
        result.update(await request(node,'quit'))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('clip',type=Path)
    parser.add_argument('scenario',choices=list(SCENARIOS))
    parser.add_argument('--card',type=Path)
    args=parser.parse_args()
    from importlib.metadata import version
    result=dict(scenario=args.scenario,legs=[],full=bool(args.card),python=sys.version.split()[0],
                aiortc=version('aiortc'),aioice=version('aioice'),av=version('av'))
    try:
        asyncio.run(asyncio.wait_for(execute(args,result),120))
    except Exception as exc:
        import traceback
        result.update(error=type(exc).__name__,
                      where=[f'{Path(f.filename).name}#{f.lineno}' for f in traceback.extract_tb(exc.__traceback__)[-6:]])
    print(json.dumps(result,separators=(',',':'),allow_nan=False),flush=True)
    return int('error' in result)


if __name__=='__main__':
    sys.exit(main())
