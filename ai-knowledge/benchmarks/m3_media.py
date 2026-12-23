"""Paired CPU frame conversion vs separate, rate-limited real M3 dialogue process."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
from time import perf_counter


async def client():
    from m3_lab import E5, ROOT, CASES, LocalModel, HybridSearch, PostgresKnowledge, options, identity
    tenant = json.loads((ROOT/(E5+".json")).read_bytes())["tenant"]
    model = LocalModel(ROOT/"models",E5)
    app = await PostgresKnowledge.connect(max_size=1,**options("m2_app"))
    service = HybridSearch(app,model)
    questions = [q for _,*qs in CASES for q in qs]
    try:
        for row in range(2):
            print("ready",flush=True)
            if input()!="start":
                raise ValueError("Unexpected signal")
            times = []
            start = perf_counter()
            for i in range(24):
                await asyncio.sleep(max(0,start+.25*i-perf_counter()))
                result = await service.search(identity(tenant),questions[(i+row*24)%30],use_cache=False)
                if result.status!="ok" or result.embedding_calls!=1:
                    raise RuntimeError(result.status)
                times.append(result.elapsed_ms)
            print(json.dumps(times),flush=True)
    finally:
        await app.close()


async def frames():
    from dispatch import host,stats
    from media_cpu import sample
    root = Path(__file__).resolve().parents[2]/"output"/"knowledge-m3-local"
    proc = await asyncio.create_subprocess_exec(str(root/"venv/Scripts/python.exe"),"-B",__file__,"client",
        stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE)
    groups = []
    try:
        if (await proc.stdout.readline()).strip()!=b"ready":
            raise RuntimeError("Client startup failed")
        with tempfile.TemporaryDirectory() as tmp:
            for i,load in enumerate((False,True,True,False)):
                g = host(Path(tmp)/str(i),False)
                if load:
                    if i==2 and (await proc.stdout.readline()).strip()!=b"ready":
                        raise RuntimeError("No client")
                    proc.stdin.write(b"start\n")
                    await proc.stdin.drain()
                report = await sample(g,False)
                times = json.loads(await proc.stdout.readline()) if load else []
                groups.append(dict(frames=report,search_ms=stats(times) if load else None))
        if await proc.wait():
            raise RuntimeError("Client failed")
    finally:
        if proc.returncode is None:
            proc.terminate()
            await proc.wait()
    print(json.dumps(groups))
    (root/("media-"+sys.argv[1]+".json")).write_text(json.dumps(groups,indent=2))


if __name__=="__main__":
    asyncio.run(client() if sys.argv[1]=="client" else frames())
