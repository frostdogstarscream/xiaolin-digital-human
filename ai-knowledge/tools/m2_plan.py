"""Aggregate query plan only, for synthetic performance fixtures."""
import asyncio,json,sys
from uuid import UUID
from m2_db import ROOT,options
from m2_samples import context
from ai_knowledge.adapters.postgres import PostgresKnowledge,_NEAREST

async def main():
    ctx = context(json.loads((ROOT/"benchmark-tenants.json").read_text())['5000'])
    if ctx.tenant_id != "test-"+UUID(ctx.tenant_id.removeprefix("test-")).hex:
        raise ValueError("Synthetic tenant required")
    app = await PostgresKnowledge.connect(**options("m2_app"))
    try:
        async with app.transaction(ctx) as db:
            if "generic" in sys.argv:
                await db.execute("SET LOCAL plan_cache_mode=force_generic_plan")
                await db.execute("PREPARE diag(text,text,text,text[],integer) AS "+_NEAREST)
                plan = await db.fetchval("EXPLAIN (FORMAT JSON, ANALYZE,TIMING OFF,BUFFERS) EXECUTE diag('"
                        +json.dumps([1]*1024)+"','"+ctx.tenant_id+"','p1024','{public}',6)")
                await db.execute("DEALLOCATE diag")
            else:
                plan = await db.fetchval("EXPLAIN (FORMAT JSON, ANALYZE, TIMING OFF, BUFFERS) "+_NEAREST,
                                        json.dumps([1]*1024),ctx.tenant_id,"p1024",["public"],6)
            obj = json.loads(plan)[0]
            def walk(p):
                yield (p["Node Type"],p.get("Relation Name",""),p["Actual Rows"],p["Actual Loops"],
                       p.get("Rows Removed by Filter",0),p["Shared Hit Blocks"])
                for sub in p.get("Plans",[]):
                    yield from walk(sub)
            print(obj["Execution Time"])
            nodes = list(walk(obj["Plan"]))
            print(*sorted(nodes,key=lambda x:x[3]*(x[2]+x[4]),reverse=True)[:12],sep="\n")
    finally:
        await app.close()

if __name__=="__main__":
    asyncio.run(main())
