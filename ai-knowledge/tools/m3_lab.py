"""M3 evaluation against an isolated, per-model copy of the migrated business rows."""
import asyncio
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic
from ai_knowledge.adapters.onnx_local import BGE, E5, CROSS, LocalModel
from ai_knowledge.adapters.postgres import PostgresKnowledge
from ai_knowledge.hybrid import HybridSearch, normalize, terms
from m2_db import admin, options, SQL
from m2_import import context

ROOT = Path(__file__).resolve().parents[2]/"output"/"knowledge-m3-local"

# Ground truth was labeled by source topic before testing. No runtime keyword routes.
CASES = [
 ("场地配备","示例馆样本CA13","示例馆样本CA14","示例馆样本CA15"),
 ("示例馆样本CA17","示例馆样本CA18","示例馆样本CA19","示例馆样本CA20"),
 ("精神传承","示例馆样本CA23","示例馆样本CA24","示例馆样本CA25"),
 ("对内培训","示例馆样本CA28","示例馆样本CA29","示例馆样本CA30"),
 ("概况与定位","示例馆样本CA33","示例馆有多少展项？","示例馆样本CA35"),
 ("示例馆样本CA37","示例馆样本CA38","示例馆样本CA39","示例馆样本CA40"),
 ("分层分级","示例馆样本CA43","示例馆样本CA44","示例馆样本CA45"),
 ("示例馆样本CA47","示例馆样本CA48","示例馆样本CA49","示例馆样本CA50"),
 ("领衔人","示例馆样本CA53","示例馆样本CA54","示例馆样本CA55"),
 ("小微创新","示例馆样本CA58","示例馆样本CA59","示例馆样本CA60"),
]
FAQ = [
    ("示例馆在哪里",0,"示例馆位于","。"),
    ("示例馆样本QU06",4,"示例馆创建于","，"),
    ("示例馆问题13",8,"示例馆样本FA19","，"),
    ("示例馆问题30",6,"示例馆样本FA24","。"),
    ("示例馆问题07",4,"现有劳模导师","。"),
]
UNKNOWN = ["示例馆样本QU08","明天的天气怎么样","今年年会在哪个酒店","你们的邮编是多少","示例馆每月房租是多少钱"]

def identity(tenant, avatar="peizong"):
    return replace(context(avatar),tenant_id=tenant,mode="fay_reader",deadline=monotonic()+90)

async def source(reader):
    async with reader.transaction(context("peizong")) as db:
        rows = await db.fetch("""SELECT c.chunk,c.body,v.title,v.original_at FROM ak.chunk c
          JOIN ak.document_version v USING(tenant,base,document,version) WHERE c.base='peizong-legacy'""")
    return ordered(rows)

def ordered(rows):
    ordered_rows = [next(dict(r) for r in rows if tag in r["title"]) for tag,*_ in CASES]
    if len(rows)!=10 or len({r["chunk"] for r in ordered_rows})!=10:
        raise ValueError("Unexpected archive")
    return ordered_rows

async def migrate(db):
    sql = SQL.with_name("003_search.sql").read_text(encoding="utf8")
    checksum = sha256(sql.encode()).hexdigest()
    async with db.transaction():
        await db.execute("SELECT pg_advisory_xact_lock(712002)")
        old = await db.fetchval("SELECT checksum FROM public.knowledge_migrations WHERE version=3")
        if old is None:
            await db.execute("SET LOCAL ROLE m2_owner")
            await db.execute(sql)
            await db.execute("RESET ROLE")
            await db.execute("INSERT INTO public.knowledge_migrations VALUES(3,$1)",checksum)
        elif old != checksum:
            raise RuntimeError("M3 migration mismatch")

def faq_rows(rows):
    for q,i,start,end in FAQ:
        r = rows[i]
        content = r["body"]
        a = content.index(start)
        answer = content[a:content.index(end,a)]+"。"
        yield normalize(q),r["chunk"],answer

async def provision(db, editor, rows, model):
    space = model.space
    version = sha256(json.dumps([rows,vars(space),FAQ],sort_keys=True).encode()).hexdigest()
    tenant = "lab-m3-"+version[:16]
    if await db.fetchval("SELECT current_release FROM ak.base WHERE tenant=$1 AND base='studio'",tenant)==version:
        return tenant
    vectors = [model.embed(r["title"]+"\n"+r["body"],query=False) for r in rows]
    async with db.transaction():
        await db.execute("INSERT INTO ak.tenant VALUES($1) ON CONFLICT DO NOTHING",tenant)
        await db.execute("INSERT INTO ak.profile VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT DO NOTHING",
                         tenant,*vars(space).values())
        await db.execute("INSERT INTO ak.base VALUES($1,'studio') ON CONFLICT DO NOTHING",tenant)
        for role in ("peizong","xiaolin"):
            await db.execute("INSERT INTO ak.avatar VALUES($1,$2) ON CONFLICT DO NOTHING",tenant,role)
            for user,kind,grant in [("migration-review","verified","shared_read"),("publisher","manager","manage")]:
                await db.execute("INSERT INTO ak.subject VALUES($1,$2,'isolated',$3) ON CONFLICT DO NOTHING",tenant,user,kind)
                await db.execute("INSERT INTO ak.avatar_access VALUES($1,$2,$3,'isolated') ON CONFLICT DO NOTHING",tenant,role,user)
                await db.execute("INSERT INTO ak.permission VALUES($1,'studio',$2,'isolated',$3) ON CONFLICT DO NOTHING",tenant,user,grant)
        await db.execute("INSERT INTO ak.binding VALUES($1,'studio','peizong') ON CONFLICT DO NOTHING",tenant)
        if not await db.fetchval("SELECT 1 FROM ak.release WHERE tenant=$1",tenant):
            await db.execute("INSERT INTO ak.release(tenant,base,release,profile) VALUES($1,'studio',$2,$3)",tenant,version,space.profile)
            for r,vector in zip(rows,vectors):
                key=r["chunk"]
                await db.execute("INSERT INTO ak.document VALUES($1,'studio',$2,'archive94')",tenant,key)
                await db.execute("INSERT INTO ak.document_version VALUES($1,'studio',$2,'legacy',$3,$4)",
                                 tenant,key,r["title"],r["original_at"])
                await db.execute("INSERT INTO ak.release_entry VALUES($1,'studio',$2,$3,'legacy')",tenant,version,key)
                await db.execute("INSERT INTO ak.chunk VALUES($1,'studio',$2,$2,'legacy',0,$3,NULL)",tenant,key,r["body"])
                await db.execute("INSERT INTO ak.embedding VALUES($1,'studio',$2,$3,$4,$5::text::vector)",
                                 tenant,key,space.profile,space.dimensions,json.dumps(vector))
                await db.execute("""INSERT INTO ak.lexeme VALUES($1,'studio',$2,
                    setweight(to_tsvector('simple',$3),'A') || setweight(to_tsvector('simple',$4),'D'))""",
                    tenant,key," ".join(terms(r["title"]))," ".join(terms(r["body"])))
            for q,key,answer in faq_rows(rows):
                await db.execute("INSERT INTO ak.faq VALUES($1,'studio',$2,$3,$4,$5,true)",tenant,version,q,key,answer)
    await editor.publish(replace(context("peizong",manager=True),tenant_id=tenant),"studio",version)
    return tenant
