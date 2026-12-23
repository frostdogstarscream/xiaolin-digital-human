"""Real PG + pgvector checks. Explicit invocation only, with tools/ on PYTHONPATH."""
import asyncio
from dataclasses import replace
import unittest
from time import monotonic

import asyncpg
from ai_knowledge.adapters.postgres import PostgresKnowledge
from ai_knowledge.adapters.pg_worker import PostgresWorker
from ai_knowledge.contracts import Rejected
from m2_db import admin,options
from m2_samples import setup,context,draft,publish,V1,V2,X,Y


class Lab(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = await admin()
        self.addAsyncCleanup(self.db.close)
        self.t = await setup(self.db)
        self.app = await PostgresKnowledge.connect(max_size=1,**options("m2_app"))
        self.addAsyncCleanup(self.app.close)
        self.editor = await PostgresKnowledge.connect(max_size=1,**options("m2_editor"))
        self.addAsyncCleanup(self.editor.close)
        self.x = context(self.t)
        self.p = context(self.t,"peizong")
        self.manager = context(self.t,"peizong","admin",kind="manager")
        await publish(self.editor,self.t,"public","r1")
        await publish(self.editor,self.t,"studio","s1")
        await publish(self.editor,self.t,"private","p1")

    async def bodies(self,ctx):
        r = await self.app.search_vector(ctx,V1,X)
        self.assertIn(r.status,('ok','empty'))
        return sorted(e.content for e in r.evidence)

    async def test_shared_and_exclusive(self):
        self.assertEqual(await self.bodies(self.x),['private-p1','public-r1'])
        self.assertEqual(await self.bodies(self.p),['private-p1','public-r1','studio-s1'])
        self.assertEqual(await self.bodies(context(self.t,user="bob")),['public-r1'])
        self.assertEqual(await self.bodies(context(self.t,scope='other')),[])
        self.assertEqual(await self.bodies(replace(self.x,grants=frozenset({'shared_read'}))),['public-r1'])

    async def test_unauthorized_role_scope_or_policy(self):
        for field in [dict(avatar_id="no"),dict(principal_id="no"),dict(scope="no"),dict(policy_version=2),
                      dict(tenant_id="no"),dict(identity_kind="manager"),dict(validation=True),
                      dict(avatar_id="peizong",principal_id="bob")]:
            value = await self.app.search_vector(replace(self.x,**field),V1,X)
            self.assertEqual((value.status,value.evidence),("forbidden",[]))

    async def test_two_tenants_identical_keys_and_foreign_keys(self):
        second = await setup(self.db,bases=("public",))
        await publish(self.editor,second,"public","r2")
        self.assertEqual(await self.bodies(context(second)),["public-r2"])
        self.assertNotIn("public-r2",await self.bodies(self.x))
        with self.assertRaises(asyncpg.ForeignKeyViolationError):
            await self.db.execute("INSERT INTO ak.binding VALUES($1,'studio','xiaolin')",second)

    async def test_revoke_and_expiry(self):
        await self.db.execute("UPDATE ak.binding SET valid_until=now() WHERE tenant=$1 AND base='public' AND avatar='xiaolin'",self.t)
        self.assertEqual(await self.bodies(self.x),["private-p1"])
        await self.db.execute("DELETE FROM ak.permission WHERE tenant=$1 AND actor='alice' AND base='private'",self.t)
        self.assertEqual(await self.bodies(self.x),[])
        await self.db.execute("UPDATE ak.subject SET policy_version=2 WHERE tenant=$1 AND actor='alice'",self.t)
        self.assertEqual((await self.app.search_vector(self.p,V1,X)).status,"forbidden")
        self.assertEqual(await self.bodies(replace(self.p,policy_version=2)),["public-r1","studio-s1"])

    async def test_direct_sql_rls_and_write_rejection(self):
        async with self.app.transaction(self.x) as db:
            for table in ("base","document","document_version","chunk","embedding","release_entry","release"):
                self.assertEqual(await db.fetchval(f"SELECT count(*) FROM ak.{table}"),2)
            self.assertFalse(await db.fetchval("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=current_user"))
        with self.assertRaises(asyncpg.InsufficientPrivilegeError):
            async with self.app.transaction(self.x,write=True) as db:
                await db.execute("DELETE FROM ak.chunk")
        with self.assertRaises(asyncpg.InsufficientPrivilegeError):
            await self.app.publish(self.manager,"public","r1")
        with self.assertRaises(asyncpg.InsufficientPrivilegeError):
            await self.editor.publish(replace(self.manager,avatar_id='xiaolin'),"studio","s1")
        with self.assertRaises(asyncpg.InsufficientPrivilegeError):
            async with self.editor.transaction(self.manager,write=True) as db:
                await db.execute("UPDATE ak.base SET current_release=NULL")

    async def test_pool_after_cancel_exception_and_success(self):
        self.assertEqual(await self.bodies(self.x),["private-p1","public-r1"])
        ready = asyncio.Event()
        async def hang():
            async with self.app.transaction(self.p) as db:
                ready.set()
                await db.execute("SELECT pg_sleep(3)")
        task = asyncio.create_task(hang())
        await asyncio.wait_for(ready.wait(),1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        with self.assertRaises(asyncpg.DivisionByZeroError):
            async with self.app.transaction(self.x) as db:
                await db.execute("SELECT 1/0")
        async with self.app.pool.acquire() as db:
            self.assertIsNone(await db.fetchval("SELECT ak.ctx('actor')"))
            self.assertEqual(await db.fetchval("SELECT count(*) FROM ak.chunk"),0)
        self.assertEqual(await self.bodies(context(self.t,user="bob")),["public-r1"])

    async def test_visitor_private_memory_and_duplicate(self):
        user = context(self.t,user="visitor",kind="visitor")
        self.assertEqual(await self.bodies(user),["public-r1"])
        insert = "INSERT INTO ak.memory VALUES($1,'xiaolin','alice','s','1','synthetic')"
        async with self.app.transaction(self.x,write=True) as db:
            await db.execute(insert,self.t)
        with self.assertRaises(asyncpg.UniqueViolationError):
            async with self.app.transaction(self.x,write=True) as db:
                await db.execute(insert,self.t)
        for ctx in [user,self.p,context(self.t,user='bob'),context(self.t,scope="other")]:
            async with self.app.transaction(ctx) as db:
                self.assertFalse(await db.fetchval("SELECT count(*) FROM ak.memory"))
            with self.assertRaises(asyncpg.InsufficientPrivilegeError):
                async with self.app.transaction(ctx,write=True) as db:
                    await db.execute(insert,self.t)
        with self.assertRaises(asyncpg.InsufficientPrivilegeError):
            async with self.app.transaction(user,write=True) as db:
                await db.execute("INSERT INTO ak.memory VALUES($1,'xiaolin','visitor','s','2','x')",self.t)

    async def test_publish_rollback_and_immutable_content(self):
        await publish(self.editor,self.t,"public","r2",profile=V2,vec=Y)
        for ctx in [self.x,self.p]:
            old = await self.app.search_vector(ctx,V1,X)
            self.assertEqual(old.status,"partial")
            self.assertNotIn('public-r1',[e.content for e in old.evidence])
            result = await self.app.search_vector(ctx,V2,Y)
            self.assertEqual([e.content for e in result.evidence],['public-r2'])
        with self.assertRaisesRegex(asyncpg.PostgresError,"immutable"):
            async with self.editor.transaction(self.manager,write=True) as db:
                await db.execute("INSERT INTO ak.chunk VALUES($1,'public','x','r2','r2',2,'later',2)",self.t)
        await self.editor.publish(self.manager,'public','r1')
        self.assertIn("public-r1",await self.bodies(self.x))
        self.assertIn("public-r1",await self.bodies(self.p))

    async def test_incomplete_release_and_draft_hidden(self):
        async with self.editor.transaction(self.manager,write=True) as db:
            await draft(db,self.t,"public","draft",with_embedding=False)
        with self.assertRaisesRegex(asyncpg.PostgresError,"incomplete"):
            await self.editor.publish(self.manager,"public","draft")
        self.assertEqual(await self.bodies(self.x),["private-p1","public-r1"])

    async def test_vector_space_strict(self):
        for field in (dict(model="other"),dict(normalization="new"),dict(preprocessing="new"),
                      dict(query_instruction="new"),dict(revision="new")):
            r = await self.app.search_vector(self.x,replace(V1,**field),X)
            self.assertEqual((r.status,r.evidence,r.coverage["comparable"]),("partial",[],0))
        for vec in ([1],[0,0,0],[1,float('nan'),0]):
            with self.assertRaises(ValueError):
                await self.app.search_vector(self.x,V1,vec)
        with self.assertRaises(asyncpg.CheckViolationError):
            await publish(self.editor,self.t,"public","short",vec=[1.,0.])
        with self.assertRaises(asyncpg.ForeignKeyViolationError):
            await publish(self.editor,self.t,"public","mismatch",profile=replace(V1,dimensions=2),vec=[1.,0.])
        self.assertIn("public-r1",await self.bodies(self.x))

    async def test_deadline_and_disconnect(self):
        for ctx,status in [(replace(self.x,deadline=monotonic()-1),"timeout"),
                           (replace(self.p,cancelled=lambda:True),"cancelled")]:
            result = await self.app.search_vector(ctx,V1,X)
            self.assertEqual((result.status,result.evidence),(status,[]))

    async def test_parallel_mixed_principals_no_leak(self):
        app = await PostgresKnowledge.connect(max_size=4,**options("m2_app"))
        self.addAsyncCleanup(app.close)
        cases = [(self.p,3),(self.x,2),(context(self.t,user='bob'),1),
                 (context(self.t,scope='other'),0)]
        async def read(ctx,count):
            r = await app.search_vector(ctx,V1,X)
            self.assertEqual(r.status,"ok" if count else "empty")
            self.assertEqual(len(r.evidence),count)
            if count<3:
                self.assertFalse(any(e.title=="studio" for e in r.evidence))
        await asyncio.gather(*(read(*cases[i%4]) for i in range(40)))

    async def test_scope_grants_and_deny_manager_on_app(self):
        with self.assertRaises(PermissionError):
            await PostgresKnowledge.connect(**options("postgres"))
        with self.assertRaises(asyncpg.InsufficientPrivilegeError):
            async with self.editor.transaction(self.manager,write=True) as db:
                await db.execute("UPDATE ak.profile SET normalization='other'")
        other = await setup(self.db)
        with self.assertRaises(asyncpg.InsufficientPrivilegeError):
            async with self.editor.transaction(self.manager,write=True) as db:
                await db.execute("INSERT INTO ak.release(tenant,base,release,profile) VALUES($1,'public','forbidden','v1')",other)
        self.assertEqual((await self.app.search_vector(replace(self.x,grants=frozenset()),V1,X)).status,"forbidden")

    async def test_timeout_waiting_for_pool(self):
        async with self.app.pool.acquire():
            value = await self.app.search_vector(replace(self.x,deadline=monotonic()+.03),V1,X)
            self.assertEqual(value.status,"timeout")
        self.assertEqual(await self.bodies(self.x),["private-p1","public-r1"])

    async def test_dedicated_worker_shutdown_and_cancel(self):
        from unittest.mock import patch
        import threading
        worker = await PostgresWorker.connect(max_size=1,**options("m2_app"))
        self.addAsyncCleanup(worker.close)
        self.assertEqual(len(await worker.catalog(self.x)),2)
        ready = threading.Event()
        async def stall(*args,**kwargs):
            ready.set()
            await asyncio.sleep(3)
        with patch.object(worker.db,"search_vector",stall):
            task = asyncio.create_task(worker.search_vector(self.x,V1,X))
            self.assertTrue(await asyncio.to_thread(ready.wait,1))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        hit = await worker.search_vector(self.x,V1,X)
        self.assertEqual((hit.status,len(hit.evidence)),("ok",2))
        await worker.close()
        self.assertFalse(worker._thread.is_alive())
        with self.assertRaises(RuntimeError):
            await worker.search_vector(self.x,V1,X)

    async def test_read_only_role_cannot_change_permissions(self):
        with self.assertRaises(asyncpg.InsufficientPrivilegeError):
            async with self.app.transaction(self.x,write=True) as db:
                await db.execute("UPDATE ak.permission SET access_kind='manage' WHERE tenant=$1",self.t)
        with self.assertRaises(asyncpg.InsufficientPrivilegeError):
            async with self.editor.transaction(self.manager,write=True) as db:
                await db.execute("UPDATE ak.binding SET enabled=false WHERE tenant=$1",self.t)

    async def test_cosine_order_and_mixed_version_visibility(self):
        await publish(self.editor,self.t,"public","r2",vec=Y)
        top = await self.app.search_vector(self.x,V1,[.01,1.,0.],limit=1)
        self.assertEqual(top.evidence[0].content,"public-r2")
        self.assertTrue(.999 < top.evidence[0].score <= 1.)
        await publish(self.editor,self.t,"public","r3",vec=Y,profile=V2)
        async with self.app.transaction(self.x) as db:
            self.assertEqual(await db.fetchval("SELECT count(*) FROM ak.embedding WHERE base='public' AND profile='v1'"),0)
            self.assertEqual(await db.fetchval("SELECT count(*) FROM ak.document_version WHERE base='public'"),1)
            self.assertEqual(await db.fetchval("SELECT count(*) FROM ak.chunk WHERE base='public'"),1)
        self.assertEqual((await self.app.search_vector(self.x,V1,X)).coverage['skipped'],1)

    async def test_republish_while_query_in_flight(self):
        from unittest.mock import patch
        original = asyncpg.Connection.fetch
        async def switch(conn,sql,*args,**kwargs):
            rows = await original(conn,sql,*args,**kwargs)
            if "top_chunks" in sql:
                await publish(self.editor,self.t,"public","r2")
            return rows
        with patch.object(asyncpg.Connection,'fetch',switch):
            r = await self.app.search_vector(self.x,V1,X)
        self.assertEqual((r.status,r.evidence),("cancelled",[]))
        self.assertIn("public-r2",await self.bodies(self.x))


    async def test_revoke_in_flight(self):
        from unittest.mock import patch
        original = asyncpg.Connection.fetch
        async def revoke(conn,sql,*args,**kwargs):
            rows = await original(conn,sql,*args,**kwargs)
            if "top_chunks" in sql:
                await self.db.execute("UPDATE ak.base SET enabled=false WHERE tenant=$1 AND base='public'",self.t)
            return rows
        with patch.object(asyncpg.Connection,'fetch',revoke):
            value = await self.app.search_vector(self.x,V1,X)
        self.assertEqual((value.status,value.evidence),("cancelled",[]))


if __name__=="__main__":
    unittest.main(verbosity=2)
