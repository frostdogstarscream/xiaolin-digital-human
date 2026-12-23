"""Private Unix socket in M3's isolated network namespace. Fixed Peizong lab identity."""
import asyncio
import json
from pathlib import Path
from time import monotonic
from dataclasses import replace
from m3_lab import ROOT,BGE,CROSS,identity,options,PostgresKnowledge,LocalModel,HybridSearch
from ai_knowledge.integrations.fay import FayReadAdapter


async def main():
    db=await PostgresKnowledge.connect(max_size=2,**options("m2_app"))
    search=HybridSearch(db,LocalModel(ROOT/"models",BGE),LocalModel(ROOT/"models",CROSS),rank_timeout=.19)
    reader=FayReadAdapter(search,rerank=True)
    tenant=json.loads(Path("tenant.json").read_text())["tenant"]
    async def serve(rx,tx):
        try:
            query=json.loads(await asyncio.wait_for(rx.readline(),2))
            ctx=replace(identity(tenant),deadline=monotonic()+.65)
            res=await reader.lookup(ctx,query)
            if res.status not in ("ok","not_requested"):
                raise RuntimeError(res.status)
            payload=dict(status=res.status,route=res.coverage.get("route","bypass"),cache=res.cache_hit,
                         ms=res.elapsed_ms,rank=res.coverage.get("rerank"),
                         matches=[dict(title=e.title,content=e.content,id=e.chunk_id,version=e.version)
                                  for e in res.evidence[:3]])
            tx.write(json.dumps(payload,ensure_ascii=False).encode()+b"\n")
            await tx.drain()
        finally:
            tx.close()
    async with await asyncio.start_unix_server(serve,"/ipc/reader.sock",limit=4096) as server:
        await server.serve_forever()


asyncio.run(main())
