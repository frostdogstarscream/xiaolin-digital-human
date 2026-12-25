"""No production traffic. Reuse the same living loopback listener for one recheck."""
import argparse
import asyncio
from importlib.metadata import version
import json
from pathlib import Path
import sys

from rtc_ice_lab import ObservedRelay,route,DRIVER
from rtc_ice_repeat_audit import WAITS,design,eligible
from rtc_lab_audit import require


async def collect(node,udp,tcp):
    config=dict(udp=udp.settings(),tcp=tcp.settings())
    before=[relay.counts.copy() for relay in (udp,tcp)]
    await route.request(node,'seed',kind='tcp',**config)
    offer=await route.request(node,'choose',attempt=2,control=False,pin='',classify=True,**config)
    evidence={k:offer[k] for k in ('tier','relay','trace')}
    del offer
    evidence.update(await route.request(node,'end'))
    for key,relay,old in zip(('udp','tcp'),(udp,tcp),before):
        evidence[key]={k:v-old[k] for k,v in relay.counts.items()}
    return evidence


async def one(node,step,wait):
    async with ObservedRelay('udp') as udp, ObservedRelay('tcp',retire=step['condition']!='natural') as tcp:
        require(tcp.server.is_serving() and tcp.server.sockets[0].getsockname()==(route.LOOP,tcp.port),'listen')
        # Only the band of the disposable test port, never a network endpoint.
        step.update(band=tcp.port//512,attempts=[],wait=0,late=False,same=None)
        reference=tcp.settings()
        first=await collect(node,udp,tcp)
        step['attempts'].append(first)
        if not eligible(first):
            return
        start=asyncio.get_running_loop().time()
        await asyncio.sleep(wait/1000)
        step['wait']=round(1000*(asyncio.get_running_loop().time()-start))
        if first['tcp']!=tcp.counts or first['udp']!=udp.counts:
            step['late']=True
            return
        require(tcp.server.is_serving() and tcp.settings()==reference and
                tcp.server.sockets[0].getsockname()==(route.LOOP,tcp.port) and
                tcp.client is None and not tcp.allocated and not tcp.work,'same')
        step['same']=True
        tcp.retire=step['condition']=='continual'
        step['attempts'].append(await collect(node,udp,tcp))


async def run(mode,data):
    async with route.browser(DRIVER) as node:
        for step in design(mode):
            data['steps'].append(step)
            await one(node,step,WAITS[data['arm']])
        data.update(await route.request(node,'quit'))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=[d+'-'+a for d in ('forward','reverse') for a in WAITS])
    parser.add_argument('--selector',action='store_true',help='Private Windows lab loop')
    args=parser.parse_args()
    mode=args.mode
    data=dict(scenario=mode,arm=mode[-1],steps=[],python=sys.version.split()[0],
             aiortc=version('aiortc'),aioice=version('aioice'),av=version('av'))
    try:
        if args.selector:
            from rtc_loop_worker import run_isolated
            run_isolated(asyncio.wait_for(run(mode,data),106),data)
        else:
            asyncio.run(asyncio.wait_for(run(mode,data),106))
    except Exception as exc:
        import traceback
        data.update(error=type(exc).__name__,
                   where=[f'{Path(f.filename).name}#{f.lineno}' for f in traceback.extract_tb(exc.__traceback__)[-5:]])
    print(json.dumps(data,separators=(',',':'),allow_nan=False),flush=True)
    return int('error' in data)


if __name__=='__main__':
    sys.exit(main())
