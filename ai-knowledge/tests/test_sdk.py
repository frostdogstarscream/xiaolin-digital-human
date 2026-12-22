import asyncio
import sqlite3
import threading
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

from ai_knowledge import CompletedTurn, KnowledgeSDK, RequestContext
from ai_knowledge.adapters.sqlite import initialize_empty
from ai_knowledge.contracts import Rejected
from ai_knowledge.integrations.fay import FayReadAdapter
from ai_knowledge.integrations.realtime import to_legacy


class Cases(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'temporary.db'
        initialize_empty(self.path)
        self.models = AsyncMock()
        self.models.embed.return_value = ("fixture", [1.,0.])
        self.models.rerank.return_value = ("rm",[dict(index=0,relevance_score=.15)])
        self.sdk = KnowledgeSDK.sqlite(tenant="org", paths={"one":self.path},
                                       shared_user="admin:default", models=self.models)
        self.addAsyncCleanup(self.sdk.close)
        self.k = self.sdk.knowledge
        self.ctx = RequestContext("org","one","user","test","s","rq","tr","verified",
            frozenset({"knowledge_read","knowledge_manage","memory_read","memory_write"}),
            time.monotonic()+20,turn_id="test")
        self.event = CompletedTurn("hello","answer","sample",True)

    def sql(self, sql, params=()):
        db = sqlite3.connect(self.path)
        try:
            with db:
                return db.execute(sql,params).fetchall()
        finally:
            db.close()

    async def test_unknown_identity_scope_and_turn(self):
        await self.k.add_text(self.ctx,'doc','test')
        for change in [dict(tenant_id='x'),dict(avatar_id='x'),dict(identity_kind='visitor'),
                       dict(turn_id=''),dict(validation=True),dict(grants=frozenset())]:
            self.assertEqual((await self.k.search(replace(self.ctx,**change),'q')).status,'forbidden')
        for change in [dict(scope="other"),dict(principal_id="other")]:
            self.assertEqual((await self.k.search(replace(self.ctx,**change),'q')).status,'empty')
        self.assertEqual(self.models.embed.await_count,1)
        self.models.rerank.assert_not_awaited()

    async def test_memory_race_and_lifecycle(self):
        save = self.sdk.memory.remember_completed
        results = await asyncio.gather(*(save(self.ctx,self.event) for _ in range(6)))
        self.assertEqual(results.count("saved"),1)
        self.assertEqual(results.count("duplicate"),5)
        self.assertEqual(self.sdk.store.generation('one'),1)
        for flags in [dict(welcome=True),dict(completed=False),dict(leaked=True),dict(answer=" ")]:
            self.assertEqual(await save(self.ctx,replace(self.event,**flags)), "skipped")
        self.assertEqual(await save(replace(self.ctx,identity_kind='visitor'),self.event),'forbidden')
        self.assertEqual(await save(replace(self.ctx,cancelled=lambda:True), self.event),'cancelled')
        self.assertEqual(self.sql("select count(*) from documents"), [(1,)])

    async def test_atomic_second_sql_failure(self):
        self.sql("""CREATE TRIGGER stop BEFORE INSERT ON documents WHEN NEW.title LIKE '%2'
                    BEGIN SELECT RAISE(ABORT,'test'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            await self.k.add_text(self.ctx,'test','a'*850)
        self.assertEqual(self.sql("select count(*) from documents"),[(0,)])
        self.assertEqual(self.sdk.store.generation('one'),0)

    async def test_background_limit_and_revoked_waiter(self):
        active = peak = 0
        started = asyncio.Event()
        release = asyncio.Event()
        revoked = threading.Event()
        async def slow(text):
            nonlocal active, peak
            active += 1
            peak = max(peak,active)
            if active == 2:
                started.set()
            await release.wait()
            active -= 1
            return "fixture",[1.,0.]
        self.models.embed.side_effect = slow
        save = self.sdk.memory.remember_completed
        jobs = [asyncio.create_task(save(replace(self.ctx,turn_id=str(i)),self.event)) for i in range(6)]
        await asyncio.wait_for(started.wait(),1)
        waiting = asyncio.create_task(save(replace(self.ctx,cancelled=revoked.is_set),self.event))
        await asyncio.sleep(0)
        revoked.set()
        release.set()
        self.assertEqual(await asyncio.gather(*jobs),["saved"]*6)
        self.assertEqual(await waiting,"cancelled")
        self.assertEqual((peak,self.models.embed.await_count),(2,6))

    async def test_abort_while_worker_is_inside_transaction(self):
        started, release = threading.Event(), threading.Event()
        original = self.sdk.store._insert

        def blocked(*args):
            key = original(*args)
            started.set()
            release.wait(2)
            return key
        self.sdk.store._insert = blocked
        task = asyncio.create_task(self.k.add_text(self.ctx,'doc','body'))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait,2))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        finally:
            release.set()
        await self.sdk.close()
        self.assertEqual(self.sql('select count(*) from documents'),[(0,)])

    async def test_cancelled_after_embedding_or_rerank(self):
        await self.k.add_text(self.ctx,'doc','body')
        revoked = threading.Event()
        ctx = replace(self.ctx,cancelled=revoked.is_set)
        self.models.embed.side_effect = lambda *a: revoked.set() or ("fixture",[1.,0.])
        self.assertEqual((await self.k.search(ctx,'q')).status,'cancelled')
        self.models.rerank.assert_not_awaited()
        revoked.clear()
        self.models.embed.side_effect = None
        self.models.rerank.side_effect = lambda *a: revoked.set() or self.models.rerank.return_value
        value = await self.k.search(ctx,'q')
        self.assertEqual((value.status,value.evidence),('cancelled',[]))

    async def test_mixed_vectors_and_bad_rerank(self):
        await self.k.add_text(self.ctx,'doc','body')
        self.sql("INSERT INTO documents VALUES ('a','knowledge','user:test','a','a','old','[1,0]',1,'')")
        self.sql("INSERT INTO documents VALUES ('b','knowledge','user:test','b','b','fixture','[1]',2,'')")
        result = await self.k.search(self.ctx,'q')
        self.assertEqual(result.status,'partial')
        self.assertEqual(result.coverage,dict(rows=3, model_mismatch=1,dimension_mismatch=1,
                                             comparable=1,possibly_truncated=False))
        self.assertEqual(to_legacy(result)['matches'][0]['score'],.15)
        for items in [[dict(index=-1,relevance_score=1)], [dict(index=0,relevance_score=float('nan'))],
                      [dict(index=0,relevance_score=.9)]*2]:
            self.models.rerank.return_value = ('rm',items)
            self.assertEqual((await self.k.search(self.ctx,'q')).status,'unavailable')
        self.sql("DELETE FROM documents WHERE title='doc'")
        value = await self.k.search(self.ctx,'q')
        self.assertEqual((value.status,to_legacy(value)['status']),('partial','unavailable'))

    async def test_thousand_row_boundary_and_early_delete(self):
        self.sql("""WITH RECURSIVE nums(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM nums WHERE i<1001)
                 INSERT INTO documents SELECT i,'knowledge','user:test','v','x','fixture','[1,0]',i,'' FROM nums""")
        result = await self.k.search(self.ctx,'q')
        self.assertEqual(result.coverage['rows'],1000)
        self.assertTrue(result.coverage['possibly_truncated'])
        self.assertEqual(len(self.models.rerank.await_args.args[1]),20)
        self.assertTrue(await self.k.delete_chunk(self.ctx,'1'))
        self.assertEqual((await self.k.summary(self.ctx))['counts']['knowledge'],1000)

    async def test_timeout_and_probe_error(self):
        await self.k.add_text(self.ctx,'doc','body')
        async def slow(*args):
            await asyncio.sleep(2)
        self.models.embed.side_effect = slow
        value = await self.k.search(replace(self.ctx,deadline=time.monotonic()+.05),'q')
        self.assertEqual(value.status,'timeout')
        self.assertEqual(to_legacy(value)['status'],'unavailable')
        self.sdk.store.probe = AsyncMock(side_effect=sqlite3.OperationalError())
        snap = await self.k.get_capabilities(self.ctx)
        self.assertEqual((snap.knowledge_read,snap.memory_read,snap.generation),('unknown','unknown',-1))

    async def test_fay_read_only(self):
        await self.k.add_text(self.ctx,'doc','body')
        adapter = FayReadAdapter(self.k)
        with self.assertRaises(Rejected):
            await adapter.lookup(self.ctx,'q')
        result = await adapter.lookup(replace(self.ctx, mode="fay_reader"),'q')
        self.assertEqual(result.evidence[0].content,'body')
        self.assertFalse(hasattr(adapter,'remember_completed'))

    async def test_missing_database_or_duplicate_paths(self):
        for paths in [dict(one=self.path, two=self.path),dict(one=self.path.with_name('missing'))]:
            with self.assertRaises((ValueError,FileNotFoundError)):
                KnowledgeSDK.sqlite(tenant='org',paths=paths,shared_user='admin',models=self.models)
