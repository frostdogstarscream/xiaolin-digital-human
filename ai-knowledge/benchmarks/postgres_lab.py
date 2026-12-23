"""Loopback, embedded query vectors only. No user text or credentials in measurements."""
import asyncio
from dataclasses import replace
import json
import math
from time import perf_counter,monotonic
from pathlib import Path
import sys
from m2_db import ROOT,options,admin
from m2_import import SPACE,load,context as archive
from m2_samples import setup,context
from ai_knowledge.adapters.postgres import PostgresKnowledge,VectorSpace

PROFILE = VectorSpace('p1024','synthetic','1',1024,'none','sine','none')


def stats(samples):
    a = sorted(samples)
    return {**{f'p{p}': round(a[math.ceil(len(a)*p/100)-1],3) for p in (50,95,99)},
            "max":round(a[-1],3),"samples":len(a)}


async def seed(db,editor,n):
    tenant = await setup(db,profiles=[PROFILE],bases=["public"])
    async with db.transaction():
        await db.execute("INSERT INTO ak.release(tenant,base,release,profile) VALUES($1,'public','r','p1024')",tenant)
        await db.execute("INSERT INTO ak.document VALUES($1,'public','doc','synthetic')",tenant)
        await db.execute("INSERT INTO ak.document_version VALUES($1,'public','doc','v','fixture',0)",tenant)
        await db.execute("INSERT INTO ak.release_entry VALUES($1,'public','r','doc','v')",tenant)
        await db.execute("""INSERT INTO ak.chunk SELECT $1,'public',i::text,'doc','v',i,
                    repeat('x',400),1 FROM generate_series(1,$2::integer) i""",tenant,n)
        await db.execute("""INSERT INTO ak.embedding SELECT $1,'public',i::text,'p1024',1024,
                    ARRAY(SELECT sin(i*d*0.001::float8)::real FROM generate_series(1,1024) d)::vector
                    FROM generate_series(1,$2::integer) i""",tenant,n)
    await editor.publish(context(tenant,user="admin",kind="manager"),"public","r")
    return tenant


async def measure(app,ctx,space,pairs,n,parallel=1):
    times = []
    async def worker(i):
        for j in range(i,n,parallel):
            key,vector = pairs[j%len(pairs)]
            t = perf_counter()
            result = await app.search_vector(ctx,space,vector,limit=6)
            times.append((perf_counter()-t)*1000)
            if result.status!="ok" or not result.evidence or result.evidence[0].chunk_id!=key:
                raise RuntimeError("Top-1 failure "+result.status)
    t = perf_counter()
    await asyncio.gather(*(worker(i) for i in range(parallel)))
    return {**stats(times),"workers":parallel,"qps":round(n/(perf_counter()-t),1),"top1":len(times)}


async def main(label):
    source,_ = load()
    app = await PostgresKnowledge.connect(**options("m2_app"))
    editor = await PostgresKnowledge.connect(**options("m2_editor"))
    db = await admin()
    try:
        marker = ROOT/"benchmark-tenants.json"
        if marker.exists():
            tenants = json.loads(marker.read_text())
        else:
            tenants = {str(n):await seed(db,editor,n) for n in (1000,5000)}
            marker.write_text(json.dumps(tenants))
        for table in ("base","document_version","document","chunk","embedding","release","release_entry"):
            await db.execute("ANALYZE ak."+table)
        results = {}
        for count in ("10","1000","5000"):
            if count=="10":
                ctx = archive("peizong")
                pairs = [("peizong-legacy/"+row["id"],json.loads(row["vector"])) for row in source["peizong"]]
                space = SPACE
            else:
                ctx = context(tenants[count])
                pairs = [("public/"+str(i),[math.sin(i*d*.001) for d in range(1,1025)])
                         for i in (1,17,123,400,900,int(count))]
                space = PROFILE
            ctx = replace(ctx,deadline=monotonic()+180)
            await measure(app,ctx,space,pairs,12,4)
            results[count] = [await measure(app,ctx,space,pairs,60),await measure(app,ctx,space,pairs,80,4)]
            print(count,results[count],flush=True)
            (ROOT/(label+".json")).write_text(json.dumps(results,indent=2))
    finally:
        await app.close()
        await editor.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv)>1 else "performance"))
