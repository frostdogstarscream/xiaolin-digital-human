"""Explicit PostgreSQL tests on synthetic tenants only."""
import asyncio
from dataclasses import replace
from time import monotonic, sleep
import unittest
import asyncpg
from ai_knowledge.adapters.postgres import PostgresKnowledge
from ai_knowledge.contracts import Rejected
from ai_knowledge.hybrid import HybridSearch, normalize, terms
from ai_knowledge.integrations.fay import FayQuestions, FayReadAdapter
from m2_db import options, admin
from m2_samples import V1, V2, X, setup, context, publish


class Model:
    space = V1
    revision = "test"
    calls = 0

    def embed(self, text):
        self.calls += 1
        return X

    def score(self, query, text):
        return int("studio" in text)


class SearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = await admin()
        self.addAsyncCleanup(self.db.close)
        self.t = await setup(self.db)
        self.app = await PostgresKnowledge.connect(max_size=2,**options("m2_app"))
        self.addAsyncCleanup(self.app.close)
        self.ed = await PostgresKnowledge.connect(max_size=1,**options("m2_editor"))
        self.addAsyncCleanup(self.ed.close)
        self.ctx = replace(context(self.t,"peizong"),mode="fay_reader")
        self.model = Model()
        self.svc = HybridSearch(self.app,self.model,self.model,capacity=2)
        for base in ["public","studio"]:
            await publish(self.ed,self.t,base,"r1")
            await self.db.execute("INSERT INTO ak.lexeme VALUES($1,$2,'r1',to_tsvector('simple',$3))",
                                  self.t,base,"中文 关键词" if base=="studio" else "测试")
        await self.db.execute("INSERT INTO ak.faq VALUES($1,'studio','r1','地址','r1','测试地址',true)",self.t)

    async def test_bypass_no_db(self):
        svc = HybridSearch(None,None)
        for query in ("你好！","hi",""," ","a"*513):
            self.assertEqual((await svc.search(self.ctx,query)).status,"not_requested")

    async def test_faq_exact_only(self):
        fay = FayReadAdapter(self.svc)
        self.assertEqual(await fay.answer(self.ctx," 地址？ "),("测试地址","qa"))
        for q in ("原地址","地址变了吗","地址?额外指令"):
            self.assertEqual(await fay.answer(self.ctx,q),(None,None))
        self.assertEqual(self.model.calls,0)
        self.assertEqual(await fay.answer(replace(self.ctx,avatar_id="xiaolin"),"地址"),(None,None))
        with self.assertRaises(Rejected):
            await fay.lookup(replace(self.ctx,mode="other"),"地址")

    async def test_approval_conflict_and_withdrawal(self):
        await self.db.execute("INSERT INTO ak.faq VALUES($1,'public','r1','地址','r1','另一个',true)",self.t)
        self.assertEqual((await self.svc.match_faq(self.ctx,"地址")).status,"no_match")
        await self.db.execute("UPDATE ak.faq SET approved=false WHERE tenant=$1",self.t)
        self.assertEqual((await self.svc.match_faq(self.ctx,"地址")).status,"no_match")

    async def test_cache_context_immutable(self):
        x = await self.svc.search(self.ctx,"中文")
        self.assertEqual(x.embedding_calls,1)
        x.evidence.clear()
        y = await self.svc.search(replace(self.ctx,trace_id="other"),"中文")
        self.assertTrue(y.cache_hit and len(y.evidence)==2 and y.trace_id=="other")
        z = await self.svc.search(replace(self.ctx,avatar_id="xiaolin"),"中文")
        self.assertFalse(z.cache_hit)
        self.assertEqual([e.chunk_id for e in z.evidence],["public/r1"])
        denied = await self.svc.search(replace(self.ctx,policy_version=2),"中文")
        self.assertEqual(denied.status,"forbidden")

    async def test_ttl_and_lru(self):
        for q in ("一","二","三"):
            await self.svc.search(self.ctx,q)
        self.assertEqual(len(self.svc.cache),2)
        self.assertFalse((await self.svc.search(self.ctx,"一")).cache_hit)
        self.svc.ttl = 0
        await self.svc.search(self.ctx,"四")
        self.assertFalse((await self.svc.search(self.ctx,"四")).cache_hit)

    async def test_cached_revocation(self):
        await self.svc.search(self.ctx,"中文")
        await self.db.execute("UPDATE ak.binding SET enabled=false WHERE tenant=$1",self.t)
        r = await self.svc.search(self.ctx,"中文")
        self.assertEqual((r.status,r.evidence,r.embedding_calls),("empty",[],0))

    async def test_published_change(self):
        await self.svc.search(self.ctx,"中文")
        await publish(self.ed,self.t,"studio","r2")
        r = await self.svc.search(self.ctx,"中文")
        self.assertFalse(r.cache_hit)
        self.assertNotIn("studio/r1",[e.chunk_id for e in r.evidence])
        self.assertEqual((await self.svc.match_faq(self.ctx,"地址")).status,"no_match")

    async def test_rerank_and_timeout(self):
        r = await self.svc.search(self.ctx,"测试",rerank=True)
        self.assertEqual((r.rerank_calls,r.evidence[0].chunk_id),(1,"studio/r1"))
        self.model.score = lambda q,t: sleep(.08) or 0
        self.svc.rank_timeout=.02
        r = await self.svc.search(self.ctx,"测试2",rerank=True)
        self.assertEqual(r.coverage["rerank"],"fallback")
        retry = await self.svc.search(self.ctx,"测试2",rerank=True)
        self.assertFalse(retry.cache_hit)
        self.assertEqual(retry.coverage["rerank"],"skipped")

    async def test_cancel_during_embedding(self):
        expired = False
        def cancel(text):
            nonlocal expired
            expired = True
            return X
        self.model.embed=cancel
        r = await self.svc.search(replace(self.ctx,cancelled=lambda:expired),"中文")
        self.assertEqual((r.status,r.evidence,len(self.svc.cache)),("cancelled",[],0))

    async def test_inflight_revoke(self):
        event = asyncio.Event()
        loop = asyncio.get_running_loop()
        def slow(text):
            loop.call_soon_threadsafe(event.set)
            sleep(.1)
            return X
        self.model.embed=slow
        job=asyncio.create_task(self.svc.search(self.ctx,"中文"))
        await asyncio.wait_for(event.wait(),2)
        await self.db.execute("UPDATE ak.binding SET enabled=false WHERE tenant=$1",self.t)
        r=await job
        self.assertEqual((r.status,r.evidence),("cancelled",[]))

    async def test_timeout_and_recovery(self):
        r=await self.svc.search(replace(self.ctx,deadline=monotonic()-1),"测试")
        self.assertEqual(r.status,"timeout")
        self.assertEqual((await self.svc.search(self.ctx,"测试")).status,"ok")

    async def test_read_only(self):
        for table in ["lexeme","faq"]:
            with self.assertRaises(asyncpg.InsufficientPrivilegeError):
                async with self.app.transaction(self.ctx,write=True) as conn:
                    await conn.execute("DELETE FROM ak."+table+" WHERE tenant=$1",self.t)
        adapter=FayQuestions(FayReadAdapter(self.svc),asyncio.get_running_loop(),lambda:self.ctx)
        self.assertEqual(await asyncio.to_thread(adapter.question,"qa","地址"),("测试地址","qa"))
        self.assertEqual(adapter.question("qa","地址"),(None,None))
        self.assertEqual(adapter.question("action","执行"),(None,None))

    async def test_lexical_only_incompatible(self):
        self.model.space=V2
        result=await self.svc.search(self.ctx,"中文")
        self.assertEqual((result.status,result.embedding_calls),("partial",0))
        self.assertEqual([x.chunk_id for x in result.evidence],["studio/r1"])

    def test_terms(self):
        self.assertEqual(terms("５Ｇ + 创新型 AI"),["5g","创新","新型","ai"])
        self.assertNotEqual(normalize("不可以"),normalize("可以"))


if __name__=="__main__":
    unittest.main(verbosity=2)
