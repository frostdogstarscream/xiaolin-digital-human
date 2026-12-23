"""Paired 50 Hz CPU frame conversion with concurrent local pgvector searches."""
import asyncio
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter,get_clock_info

from dispatch import host,stats
from media_cpu import sample
from m2_db import ROOT,options
from m2_samples import context
from ai_knowledge.adapters.postgres import PostgresKnowledge,VectorSpace
from ai_knowledge.adapters.pg_worker import PostgresWorker


async def main():
    worker = "shared-loop" not in sys.argv
    separate = "separate-client" in sys.argv
    if separate and not worker:
        raise ValueError("The separate client requires a thread-safe worker")
    app = await (PostgresWorker if worker else PostgresKnowledge).connect(**options("m2_app"))
    tenant = json.loads((ROOT/"benchmark-tenants.json").read_text())["5000"]
    profile = VectorSpace("p1024","synthetic","1",1024,"none","sine","none")
    ctx = context(tenant)
    report = []
    try:
        with TemporaryDirectory() as root:
            for i,load in enumerate([False,True,True,False]):
                times = []
                async def search():
                    start = perf_counter()
                    for j in range(24):
                        await asyncio.sleep(max(0,start+j*.25-perf_counter()))
                        started = perf_counter()
                        value = await app.search_vector(ctx,profile,[.3]*1024)
                        if value.status!="ok" or len(value.evidence)!=6:
                            raise RuntimeError(value.status)
                        times.append(1000*(perf_counter()-started))
                g = host(Path(root)/str(i),False)
                # Model a separate dialogue loop that also handles request timing
                # and results, with no per-query wakeups on the frame loop.
                async def workload():
                    if load and separate:
                        await asyncio.to_thread(lambda: asyncio.run(search()))
                    elif load:
                        await search()
                frames, _ = await asyncio.gather(sample(g,False),workload())
                report.append(dict(frames=frames,search_ms=stats(times) if load else None))
                print(i,report[-1],flush=True)
        name = "media-worker" if worker else "media-shared"
        if separate:
            name += "-separate-client"
        if "precise" in sys.argv:
            name += "-precise"
        (ROOT/(name+".json")).write_text(json.dumps(report,indent=2))
    finally:
        await app.close()


if __name__=="__main__":
    if "precise" in sys.argv:
        # Diagnostic run only. Keep the same clock for A and B; no changes to
        # Windows timer resolution, the real gateway, or its renderer.
        class ProbeLoop(asyncio.ProactorEventLoop):
            def __init__(self):
                super().__init__()
                self._clock_resolution = get_clock_info("perf_counter").resolution
            def time(self):
                return perf_counter()
        with asyncio.Runner(loop_factory=ProbeLoop) as runner:
            runner.run(main())
    else:
        asyncio.run(main())
