"""Isolated operator smoke test only. No listener, model tools, memory or actions."""
import asyncio
import json
from pathlib import Path
import sys
from ai_knowledge.integrations.fay import FayReadAdapter
from m3_lab import ROOT, BGE, CROSS, LocalModel, HybridSearch, identity, options, PostgresKnowledge


async def main():
    reader = await PostgresKnowledge.connect(max_size=1,**options("m2_app"))
    try:
        record = Path("tenant.json") if Path.cwd()==Path("/lab") else ROOT/(BGE+".json")
        tenant = json.loads(record.read_bytes())["tenant"]
        if not tenant.startswith("lab-m3-"):
            raise ValueError("Lab only")
        rank = "--rank" in sys.argv
        encoder = LocalModel(ROOT/"models",BGE)
        ranker = LocalModel(ROOT/"models",CROSS) if rank else None
        service = HybridSearch(reader,encoder,ranker,rank_timeout=.21)
        adapter = FayReadAdapter(service, rerank=rank)
        for line in sys.stdin:
            ctx = identity(tenant)
            result = await adapter.lookup(ctx,line.strip())
            direct = result.coverage.get("route")=="faq"
            print(json.dumps(dict(status=result.status, direct=direct, cache=result.cache_hit,
                ms=result.elapsed_ms, rank=result.coverage.get("rerank"),
                answer=result.evidence[0].content if direct else None,
                sources=[dict(title=e.title, id=e.chunk_id,version=e.version,
                              excerpt=e.content if "--evidence" in sys.argv else None)
                          for e in result.evidence[:3]]),ensure_ascii=False),flush=True)
    finally:
        await reader.close()


if __name__=="__main__":
    asyncio.run(main())
