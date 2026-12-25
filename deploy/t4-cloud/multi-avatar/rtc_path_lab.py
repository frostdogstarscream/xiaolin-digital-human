"""Standby path controls. Only a temporary loopback signaling socket and media peers."""
import argparse
import asyncio
from contextlib import asynccontextmanager
from importlib.metadata import version
import json
from pathlib import Path
import secrets
import sys
from unittest.mock import patch

from aiohttp import web
from rtc_route_lab import (browser,request,blackhole,substitute,connect,Reflector,LOOP,LabTurn,
                           lab_encoder_base,material)
from rtc_path_audit import SCENARIOS,scenario
from rtc_lab_audit import require
from rtc_path_proof import StandbyProof


class Signaling:
    def __init__(self,case):
        self.case=case
        self.now=0
        self.active=self.accepted=False
        self.requests=0
        self.errors=self.late=self.completed=0
        self.pending=set()
        self.tasks=[]
        self.owner=StandbyProof(LOOP,lambda:self.active,self.background,self.emit,clock=lambda:self.now)
        self.receipts=[]

    def background(self,coroutine):
        self.tasks.append(asyncio.create_task(coroutine))
        return self.tasks[-1]

    async def emit(self,kind,*,ticket,sdp):
        tier=self.tier
        blocked=(self.case in ('allocation','binding') or self.case=='alternate' and tier==0)
        if blocked:
            sdp=substitute(sdp,self.port)
        if tier==1:
            self.relay.allow(sdp)
        self.receipts.append(dict(tier=tier,blocked=blocked))
        await self.ws.send_json(dict(type=kind,ticket=ticket,sdp=sdp))

    async def handle(self,request):
        if self.accepted or request.remote!=LOOP:
            raise web.HTTPForbidden()
        self.accepted=True
        self.ws=ws=web.WebSocketResponse(max_msg_size=1024,compress=False)
        await ws.prepare(request)
        try:
            async for frame in ws:
                item=frame.json()
                if item['type']=='route_check':
                    self.requests+=1
                    self.tier=item['tier']
                    if self.owner.accept(item):
                        self.pending.add(item['ticket'])
                    else:
                        self.errors+=1
                elif item['type']=='route_done' and item['ticket'] in self.pending:
                    self.pending.remove(item['ticket'])
                    self.completed+=1
                    # WebSocket and SCTP closes are independently ordered.
                    if not self.owner.accept(item):
                        self.late+=1
                else:
                    self.errors+=1
        except Exception:
            self.errors+=1
        return ws

    @asynccontextmanager
    async def run(self):
        application=web.Application()
        path='/'+secrets.token_hex(16)
        application.router.add_get(path,self.handle)
        runner=web.AppRunner(application,access_log=None,shutdown_timeout=4)
        await runner.setup()
        try:
            await web.TCPSite(runner,LOOP,0).start()
            address,=runner.addresses
            require(address[0]==LOOP,'loopback')
            yield f'ws://{LOOP}:{address[1]}{path}'
        finally:
            self.active=False
            await runner.cleanup()
            await asyncio.gather(*self.tasks)

    def counts(self):
        return dict(requests=self.requests,errors=self.errors,answers=self.receipts,
                    completed=self.completed,late=self.late,pending=len(self.pending),
                    **self.owner.counts)

    async def probe(self,node,label):
        async with LabTurn('udp') as server,Reflector() as st,LabTurn('udp') as udp,blackhole() as sink:
            self.port,lost=sink
            self.relay=udp
            self.active=True
            advance=90000 if label=='recovered' else 30000
            self.now+=advance/1000
            before=len(self.tasks)
            try:
                result=await request(node,'probe',udp=server.settings(),proofUdp=udp.settings(),
                        stun=st.port if label in ('cooldown','recovered','direct') else None,
                        interrupt=label=='interrupt',advance=advance)
                if len(self.tasks)>before:
                    await asyncio.gather(*self.tasks[before:])
                return dict(label=label,bindings=st.bindings,allocations=server.counts['allocations'],
                            media=server.counts['outbound']+server.counts['inbound'],
                            sink=lost['attempts'],turn=udp.counts,**result)
            finally:
                self.active=False


async def execute(args,result,*,plan=scenario,driver=None,start_options=None,monitor=None):
    if args.scenario=='interrupt' and args.arm!='B':
        raise ValueError('Requires confirmation')
    base=lab_encoder_base() if args.card else None
    sound=material(args.clip)
    signals=Signaling(args.scenario)
    driver=driver or Path(__file__).with_suffix('.cjs')
    try:
        with patch('aioice.ice.get_host_addresses',return_value=[LOOP]):
            async with signals.run() as url,browser(driver) as node:
                await request(node,'start',url=url,arm=args.arm,**(start_options or {}))
                for step in plan(args.scenario,args.arm):
                    state=dict(expected=step.tier,blocked=step.block)
                    result['legs'].append(state)
                    started=asyncio.get_running_loop().time()
                    try:
                        await connect(node,step,state,sound,args.card,base,signals.probe,monitor=monitor)
                    finally:
                        state['elapsed']=round(1000*(asyncio.get_running_loop().time()-started))
                result.update(await request(node,'quit'))
    finally:
        result['proof']=signals.counts()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('clip',type=Path)
    parser.add_argument('scenario',choices=SCENARIOS)
    parser.add_argument('arm',choices=['A','B'])
    parser.add_argument('--card',type=Path)
    args=parser.parse_args()
    result=dict(scenario=args.scenario,arm=args.arm,legs=[],full=bool(args.card),python=sys.version.split()[0],
                aiortc=version('aiortc'),aioice=version('aioice'),av=version('av'),aiohttp=version('aiohttp'))
    try:
        asyncio.run(asyncio.wait_for(execute(args,result),100))
    except Exception as exc:
        import traceback
        result.update(error=type(exc).__name__,
                      where=[f'{Path(f.filename).name}#{f.lineno}' for f in traceback.extract_tb(exc.__traceback__)[-6:]])
    print(json.dumps(result,separators=(',',':'),allow_nan=False),flush=True)
    return int('error' in result)


if __name__=='__main__':
    sys.exit(main())
