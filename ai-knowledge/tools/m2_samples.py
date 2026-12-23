"""Synthetic fixtures in unique local lab tenants, independent of the source archive."""
import json
from time import monotonic
from uuid import uuid4

from ai_knowledge.adapters.postgres import VectorSpace
from ai_knowledge.contracts import RequestContext

V1 = VectorSpace("v1","fixture","2026-01",3,"l2","p1","query")
V2 = VectorSpace("v2","fixture","2026-02",3,"l2","p2","query")
X = [1.,0.,0.]
Y = [0.,1.,0.]


def context(tenant,avatar="xiaolin",user="alice",scope="s",*,version=1,kind="verified"):
    return RequestContext(tenant,avatar,user,scope,"sess","request","trace",kind,
        frozenset({"shared_read","knowledge_read","memory_read","memory_write","knowledge_manage"}),
        monotonic()+120,turn_id="turn",policy_version=version)


async def setup(db, *, profiles=(V1,V2), bases=("public","studio","private")):
    tenant = "test-"+uuid4().hex
    async with db.transaction():
        await db.execute("INSERT INTO ak.tenant VALUES($1)",tenant)
        for space in profiles:
            await db.execute("INSERT INTO ak.profile VALUES($1,$2,$3,$4,$5,$6,$7,$8)",tenant,*vars(space).values())
        for role in ("xiaolin","peizong"):
            await db.execute("INSERT INTO ak.avatar VALUES($1,$2)",tenant,role)
        for name,kind,scope in (("alice","verified","s"),("bob","verified","s"),("alice","verified","other"),
                                ("visitor","visitor","s"),("admin","manager","s")):
            await db.execute("INSERT INTO ak.subject VALUES($1,$2,$3,$4)",tenant,name,scope,kind)
            for role in ("xiaolin","peizong"):
                if name=="bob" and role=="peizong":
                    continue
                await db.execute("INSERT INTO ak.avatar_access VALUES($1,$2,$3,$4,true,true)",tenant,role,name,scope)
        for base in bases:
            await db.execute("INSERT INTO ak.base VALUES($1,$2)",tenant,base)
            for role in (["peizong"] if base=="studio" else ["xiaolin","peizong"]):
                await db.execute("INSERT INTO ak.binding VALUES($1,$2,$3)",tenant,base,role)
            for user in (("alice",) if base=="private" else ("alice","bob","visitor")):
                await db.execute("INSERT INTO ak.permission VALUES($1,$2,$3,'s',$4)",tenant,base,user,
                                 'knowledge_read' if base=="private" else 'shared_read')
            await db.execute("INSERT INTO ak.permission VALUES($1,$2,'admin','s','manage')",tenant,base)
    return tenant


async def draft(db,tenant,base,release,*,profile=V1,vec=X,with_embedding=True):
    args = (tenant,base,release)
    await db.execute("INSERT INTO ak.release(tenant,base,release,profile) VALUES($1,$2,$3,$4)",*args,profile.profile)
    await db.execute("INSERT INTO ak.document VALUES($1,$2,$3,'fixture')",*args)
    await db.execute("INSERT INTO ak.document_version VALUES($1,$2,$3,$3,$2,NULL)",*args)
    await db.execute("INSERT INTO ak.release_entry VALUES($1,$2,$3,$3,$3)",*args)
    await db.execute("INSERT INTO ak.chunk VALUES($1,$2,$3,$3,$3,0,$2 || '-' || $3,1)",*args)
    if with_embedding:
        await db.execute("INSERT INTO ak.embedding VALUES($1,$2,$3,$4,$5,$6::text::vector)",
                         *args,profile.profile,profile.dimensions,json.dumps(vec))


async def publish(editor,tenant,base,release,**kwargs):
    ctx = context(tenant,"peizong","admin",kind="manager")
    async with editor.transaction(ctx,write=True) as db:
        await draft(db,tenant,base,release,**kwargs)
        await db.execute("SELECT ak.publish($1,$2)",base,release)
