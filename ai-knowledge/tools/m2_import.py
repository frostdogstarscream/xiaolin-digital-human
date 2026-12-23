"""Only the approved, already local knowledge snapshot. No external provider calls."""
import asyncio
import hashlib
import json
import math
from time import monotonic

from m2_db import ROOT,admin,options,init
from ai_knowledge.adapters.postgres import PostgresKnowledge, VectorSpace, encode_vector
from ai_knowledge.contracts import RequestContext

TENANT = "archive94"
SPACE = VectorSpace("legacy-v4-1024","text-embedding-v4","legacy-unknown",1024,
                    "unknown","unknown","unknown")
ACTOR = "migration-review"
ROLE_BASE = {"xiaolin":"xiaolin-legacy","peizong":"peizong-legacy"}


def context(avatar, *, manager=False):
    grants = {"knowledge_manage"} if manager else {"shared_read"}
    return RequestContext(TENANT,avatar,"publisher" if manager else ACTOR,"isolated","lab","migration","m2",
                          "manager" if manager else "verified",frozenset(grants),
                          monotonic()+30,policy_version=1,turn_id="migration")


def check(condition, message):
    if not condition:
        raise ValueError(message)


def load():
    data = (ROOT/"knowledge94.json").read_bytes()
    source = json.loads(data)
    check(set(source)==set(ROLE_BASE),"Unexpected role")
    shared = hashlib.sha256(b"local-admin").hexdigest()[:24]+":default"
    for rows in source.values():
        check(len(set(r["id"] for r in rows))==len(rows),"Duplicate source id")
        for row in rows:
            check(set(row)=={"id","user","title","content","model","vector","created"},"Invalid fields")
            check(row["user"]==shared,"Unmapped ownership requires separate review")
            check(row["model"]==SPACE.model,"Unexpected vector model")
            encode_vector(json.loads(row["vector"]),SPACE.dimensions)
    return source,hashlib.sha256(data).hexdigest()


async def provision(db):
    await db.execute("INSERT INTO ak.tenant VALUES($1) ON CONFLICT DO NOTHING",TENANT)
    await db.execute("INSERT INTO ak.profile VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT DO NOTHING",
                     TENANT,*vars(SPACE).values())
    for role,base in ROLE_BASE.items():
        await db.execute("INSERT INTO ak.avatar VALUES($1,$2) ON CONFLICT DO NOTHING",TENANT,role)
        await db.execute("INSERT INTO ak.base VALUES($1,$2) ON CONFLICT DO NOTHING",TENANT,base)
        await db.execute("INSERT INTO ak.binding VALUES($1,$2,$3) ON CONFLICT DO NOTHING",TENANT,base,role)
        for user,kind,grant in [(ACTOR,"verified","shared_read"),("publisher","manager","manage")]:
            await db.execute("INSERT INTO ak.subject VALUES($1,$2,'isolated',$3) ON CONFLICT DO NOTHING",
                             TENANT,user,kind)
            await db.execute("INSERT INTO ak.avatar_access VALUES($1,$2,$3,'isolated') ON CONFLICT DO NOTHING",
                             TENANT,role,user)
            await db.execute("INSERT INTO ak.permission VALUES($1,$2,$3,'isolated',$4) ON CONFLICT DO NOTHING",
                             TENANT,base,user,grant)


async def apply_snapshot(editor,role,rows,digest):
    base = ROLE_BASE[role]
    ctx = context(role,manager=True)
    async with editor.transaction(ctx,write=True) as db:
        old = await db.fetchval("SELECT current_release FROM ak.base WHERE base=$1",base)
        if old is not None:
            check(old==digest,"Refusing to overwrite a different snapshot")
            return 0
        if not rows:
            return 0
        await db.execute("INSERT INTO ak.release(tenant,base,release,profile) VALUES($1,$2,$3,$4)",
                         TENANT,base,digest,SPACE.profile)
        for row in rows:
            key = row["id"]
            await db.execute("INSERT INTO ak.document VALUES($1,$2,$3,'sqlite-knowledge')",TENANT,base,key)
            await db.execute("INSERT INTO ak.document_version VALUES($1,$2,$3,'legacy',$4,$5)",
                             TENANT,base,key,row["title"],row["created"])
            await db.execute("INSERT INTO ak.release_entry VALUES($1,$2,$3,$4,'legacy')",
                             TENANT,base,digest,key)
            await db.execute("INSERT INTO ak.chunk VALUES($1,$2,$3,$3,'legacy',0,$4,NULL)",
                             TENANT,base,key,row["content"])
            await db.execute("INSERT INTO ak.embedding VALUES($1,$2,$3,$4,$5,$6::text::vector)",
                             TENANT,base,key,SPACE.profile,SPACE.dimensions,row["vector"])
        await db.execute("SELECT ak.publish($1,$2)",base,digest)
        return len(rows)


async def verify(reader,role,rows):
    ctx = context(role)
    async with reader.transaction(ctx) as db:
        stored = await db.fetch("""
          SELECT c.base,c.chunk,c.body,v.title,v.original_at,p.model,e.embedding::text vec
          FROM ak.chunk c JOIN ak.document_version v USING(tenant,base,document,version)
          JOIN ak.embedding e USING(tenant,base,chunk) JOIN ak.profile p USING(tenant,profile)
        """)
        check(not await db.fetchval("SELECT count(*) FROM ak.memory"),"Unexpected memory")
    check(len(rows)==len(stored),"Row count differs")
    by_id = {row["id"]:row for row in rows}
    delta = 0.
    for rec in stored:
        row = by_id[rec["chunk"]]
        check(rec["base"]==ROLE_BASE[role] and rec["title"]==row["title"] and
              rec["body"]==row["content"] and rec["original_at"]==row["created"] and
              rec["model"]==row["model"],"Content or origin differs")
        original = json.loads(row["vector"])
        actual = json.loads(rec["vec"])
        check(len(actual)==len(original),"Dimensions differ")
        delta = max(delta,max(abs(x-y) for x,y in zip(original,actual)))
        hit = await reader.search_vector(ctx,SPACE,original,limit=1)
        check(hit.status=="ok" and hit.evidence[0].chunk_id==rec["base"]+"/"+rec["chunk"],"Self retrieval differs")
    check(delta<1e-6,"Vector precision mismatch")
    return dict(source=len(rows),stored=len(stored),self_top1=len(stored),max_component_delta=delta)


async def main():
    source,digest = load()
    await init()
    db = await admin()
    try:
        async with db.transaction():
            await db.execute("SELECT pg_advisory_xact_lock(712094)")
            if not await db.fetchval("SELECT EXISTS(SELECT FROM ak.tenant WHERE tenant=$1)",TENANT):
                await provision(db)
    finally:
        await db.close()
    editor = await PostgresKnowledge.connect(**options("m2_editor"))
    reader = await PostgresKnowledge.connect(**options("m2_app"))
    report = {"snapshot_sha256":digest,"avatars":{}}
    try:
        for role,rows in source.items():
            added = await apply_snapshot(editor,role,rows,digest)
            replay = await apply_snapshot(editor,role,rows,digest)
            check(not replay,"Duplicate import")
            report["avatars"][role] = dict(added=added,replay_added=replay,**await verify(reader,role,rows))
    finally:
        await editor.close()
        await reader.close()
    db = await admin()
    try:
        report["memory_rows"] = await db.fetchval("SELECT count(*) FROM ak.memory WHERE tenant=$1",TENANT)
        check(not report["memory_rows"],"Unexpected private data")
    finally:
        await db.close()
    path = ROOT/("migration.json" if not (ROOT/"migration.json").exists() else "recheck.json")
    path.write_text(json.dumps(report,indent=2),encoding="utf8")
    print(json.dumps(report))


if __name__=="__main__":
    asyncio.run(main())
