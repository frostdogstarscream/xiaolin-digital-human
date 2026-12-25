"""Disposable IPv4 loopback ICE checks. No online service or host configuration."""
import argparse
import asyncio
from contextlib import AsyncExitStack
from importlib.metadata import version
import json
from pathlib import Path
import sys
from unittest.mock import patch

from aioice import stun
import rtc_route_lab as route
from rtc_lab_audit import require
from rtc_ice_audit import probes

HERE=Path(__file__).resolve()
DRIVER=HERE.with_suffix('.cjs')


class ObservedRelay(route.RouteRelay):
    """Separate accepted clients, TURN requests and completed allocations."""
    def __init__(self,transport,*,retire=False):
        super().__init__(transport)
        self.retire=retire
        self.counts.update(accepts=0,retired=0,requests=0,responses=0)

    async def _tcp(self,reader,writer):
        require(writer.get_extra_info('peername')[0]==route.LOOP,'local')
        self.counts['accepts']+=1
        if self.retire:
            # Only for a synthetic failure. No traffic is read or forwarded.
            self.counts['retired']+=1
            writer.close()
            return
        await super()._tcp(reader,writer)

    def _handle(self,msg,address):
        if msg.message_class==stun.Class.REQUEST and msg.message_method==stun.Method.ALLOCATE:
            self.counts['requests']+=1
        super()._handle(msg,address)

    def _send(self,data,address):
        self.counts['responses']+=1
        super()._send(data,address)


async def gather(node,item):
    kind=item['kind']
    attempt={'tcp':2,'udp':1}[kind]
    async with AsyncExitStack() as stack:
        udp=await stack.enter_async_context(ObservedRelay('udp'))
        tcp=await stack.enter_async_context(ObservedRelay('tcp',retire=item['retire']))
        item.update(stage='start',tcp=tcp.counts,udp=udp.counts)
        config=dict(tcp=tcp.settings(),udp=udp.settings())
        await route.request(node,'seed',kind=kind,**config)
        item['stage']='gather'
        result=await route.request(node,'choose',attempt=attempt,control=False,pin='',**config)
        # SDP and credentials never become part of a recorded diagnostic.
        item.update(trace=result['trace'],tier=result['tier'],relay=result['relay'],stage='close')
        item.update(await route.request(node,'end'))
    item['stage']='done'


async def sweep(result,reverse):
    async with route.browser(DRIVER) as node:
        for step in probes(reverse):
            result['steps'].append(step)
            await gather(node,step)
        result.update(await route.request(node,'quit'))


async def media(args,result):
    result.update(full=bool(args.card),legs=[])
    base=route.lab_encoder_base() if args.card else None
    sound=route.material(args.clip)
    # In this single-use worker, keep relay counters even when choose fails.
    evidence={}
    def observe(transport):
        relay=ObservedRelay(transport)
        evidence[transport]=relay.counts
        return relay
    with patch.object(route,'RouteRelay',observe):
        async with route.browser(DRIVER) as node:
            await route.request(node,'start')
            for step in route.SCENARIOS['allocation']:
                evidence={}
                state=dict(expected=step.tier,blocked=step.block,listeners=evidence)
                result['legs'].append(state)
                started=asyncio.get_running_loop().time()
                try:
                    await route.connect(node,step,state,sound,args.card,base)
                finally:
                    state['elapsed']=round(1000*(asyncio.get_running_loop().time()-started))
            result.update(await route.request(node,'quit'))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=['normal','reverse','media'])
    parser.add_argument('--card',type=Path)
    parser.add_argument('--clip',type=Path)
    args=parser.parse_args()
    if (args.mode=='media')!=bool(args.clip) or args.mode!='media' and args.card:
        parser.error('Only the media case accepts the registered calibration input')
    result=dict(scenario=args.mode,mode=args.mode,steps=[],python=sys.version.split()[0],
                aiortc=version('aiortc'),aioice=version('aioice'),av=version('av'))
    async def run():
        if args.mode=='media':
            await media(args,result)
        else:
            await sweep(result,args.mode=='reverse')
    try:
        asyncio.run(asyncio.wait_for(run(),105))
    except Exception as exc:
        import traceback
        result.update(error=type(exc).__name__,
                      where=[f'{Path(f.filename).name}#{f.lineno}' for f in traceback.extract_tb(exc.__traceback__)[-5:]])
    print(json.dumps(result,separators=(',',':'),allow_nan=False),flush=True)
    return int('error' in result)


if __name__=='__main__':
    sys.exit(main())
