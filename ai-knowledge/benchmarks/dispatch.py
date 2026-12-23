"""Measure the gateway fast path on a temporary SQLite database. No network or GPU calls."""
import asyncio
import json
import math
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from capabilities import Router, Settings
from gateway50 import Session, Gateway
from knowledge_bridge import Principal


def stats(samples):
    data = sorted(samples)
    return {f"p{pct}": round(data[math.ceil(len(data)*pct/100)-1],6) for pct in (50,95,99)} | {
        "max":round(data[-1],6), "n":len(data)}


def host(path, enabled):
    g = object.__new__(Gateway)
    g.settings = Settings(path,default_vad_ms=600)
    g.router = Router(g.settings,None)
    g.dlog = SimpleNamespace(start_turn=lambda *args,**kwargs:None)
    g.owner = Session(g,SimpleNamespace(closed=False),"bench")
    principal = Principal('bench',frozenset({"memory_read","memory_write","knowledge_read","knowledge_manage"}))
    g.identity_resolver = (lambda sid,aid:principal) if enabled else None
    g.knowledge_backends = {"xiaolin":{"knowledge_backend":"sdk_sqlite","memory_backend":"sdk_sqlite"}} if enabled else {}
    g.configure_knowledge()
    return g


async def run():
    with tempfile.TemporaryDirectory() as tmp:
        hosts = [host(Path(tmp)/str(i),bool(i)) for i in range(2)]
        for g in hosts:
            await g.owner.refresh_lookups("xiaolin")
        b = hosts[1].router.knowledge_bridge
        timings = [[],[]]
        try:
            with patch("sqlite3.connect",side_effect=AssertionError("unexpected DB")) as db, \
                    patch.object(Router,"post",side_effect=AssertionError("unexpected HTTP")) as http:
                for i in range(5500):
                    for k in (i%2,1-i%2):
                        s = hosts[k].owner
                        start = time.perf_counter_ns()
                        await s.refresh_lookups("xiaolin")
                        s.begin_turn("hi")
                        elapsed = (time.perf_counter_ns()-start)/1e6
                        if i>=500:
                            timings[k].append(elapsed)
                    if i%50 == 0:
                        await asyncio.sleep(0)
                db.assert_not_called()
                http.assert_not_called()
            diff = [b1-a for a,b1 in zip(*timings)]
            report = {"unit":"ms","legacy":stats(timings[0]),"sdk":stats(timings[1]),
                      "paired_delta":stats(diff),"sql":db.call_count,"http":http.call_count}
            g = hosts[1]
            g.router.embed = AsyncMock(return_value=("test",[1.,0.]))
            src = g.owner.begin_turn("question")
            src["completed"] = True
            ticks, depths = [], []
            stop = asyncio.Event()

            async def heartbeat():
                next_tick = time.perf_counter()
                while not stop.is_set():
                    next_tick += .020
                    await asyncio.sleep(max(0, next_tick-time.perf_counter()))
                    ticks.append(max(0,time.perf_counter()-next_tick)*1000)
                    depths.append(b.sdk.workers.pool._work_queue.qsize())

            async def save(i):
                t = dict(src,id=str(i))
                return await g.router.remember(t,"answer")

            async def ingest():
                return await g.router.add_knowledge("bench","doc","x"*11000,"xiaolin",session=g.owner)

            timer = asyncio.create_task(heartbeat())
            start = time.perf_counter()
            writes, chunks = await asyncio.gather(asyncio.gather(*(save(i) for i in range(100))),ingest())
            elapsed = time.perf_counter()-start
            stop.set()
            await timer
            counts = g.router.store.summary("bench")["counts"]
            report["load"] = dict(saved=writes.count("saved"),chunks=len(chunks),counts=counts,
                                  total_ms=round(elapsed*1000,2),heartbeat_lag=stats(ticks),
                                  max_executor_queue=max(depths))
            print(json.dumps(report,indent=2))
            if stats(diff)["p95"]>1 or counts != {"knowledge":17,"memory":100} or writes.count("saved")!=100:
                raise RuntimeError("Dispatch or storage regression")
        finally:
            await b.sdk.close()


if __name__ == "__main__":
    asyncio.run(run())
