"""Controlled short standby transitions. No microphone, role, gateway or WAN."""
import argparse
import asyncio
from importlib.metadata import version
import json
from pathlib import Path
import sys

from rtc_path_lab import execute
from rtc_pulse_audit import CASES,scenario


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('clip',type=Path)
    parser.add_argument('scenario',choices=CASES)
    parser.add_argument('arm',choices=('A','B'))
    parser.add_argument('--card',type=Path,required=True)
    parser.add_argument('--queue',choices=('A','B'),help='Observe local relay ingress for a registered trial')
    args=parser.parse_args()
    result=dict(scenario=args.scenario,arm=args.arm,legs=[],full=True,python=sys.version.split()[0],
                aiortc=version('aiortc'),aioice=version('aioice'),av=version('av'),aiohttp=version('aiohttp'))
    try:
        monitor=None
        if args.queue:
            from functools import partial
            from rtc_queue_meter import instrument
            monitor=partial(instrument,args.queue)
            result['queue']=args.queue
        run=execute(args,result,plan=scenario,driver=Path(__file__).with_suffix('.cjs'),monitor=monitor,
                    start_options={'event':args.scenario})
        from rtc_loop_worker import run_isolated
        run_isolated(asyncio.wait_for(run,65),result)
    except Exception as exc:
        import traceback
        from rtc_loop_worker import SampleFailed
        if isinstance(exc,SampleFailed):
            result['sample_fault']=exc.code
        result.update(error=type(exc).__name__,
                      where=[f'{Path(f.filename).name}#{f.lineno}' for f in traceback.extract_tb(exc.__traceback__)[-6:]])
    print(json.dumps(result,separators=(',',':'),allow_nan=False),flush=True)
    return int('error' in result)


if __name__=='__main__':
    sys.exit(main())
