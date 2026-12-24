import asyncio
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from lab_services import Catalogue, CharacterIndex, LabPort, TENANT, open_store
from scoped_dialogue import Binding, Dialogue, Policy, Rejected

ONE, TWO = "studio-amber", "studio-cyan"
QUESTION = "今天几点开放"
GRANTS = frozenset({"shared_read", "memory_read", "memory_write", "tool:guide"})


class ScopeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.allowed = True
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.books, self.memory = {}, {}
        for role, time in ((ONE, "九点"), (TWO, "十一点"), ("studio-empty", "")):
            faq = ((QUESTION, f"今天{time}开放。"),) if time else ()
            for kind in ("catalogue", "memory"):
                sdk = await open_store(self.root / (role + kind), role, kind, CharacterIndex(),
                                       create=True, articles=faq if kind == "catalogue" else ())
                self.addAsyncCleanup(sdk.close)
                if kind == "catalogue":
                    self.books[role] = Catalogue(sdk, role, 1, faq)
                else:
                    self.memory[role] = sdk.memory

    def connect(self, role=ONE, visitor="violet", *, verified=True, **flags):
        b = Binding(TENANT, role, visitor, "lab", verified, GRANTS, 1)
        p = Policy(role, role, 1, "自有人设", **flags)
        return Dialogue(b, p, self.books[role], self.memory[role],
                        LabPort(role, role, "本地", {"guide": role}),
                        LabPort(role, role, "Fay 人设", {"guide": role + " 展厅"}),
                        lambda b, p: self.allowed)

    async def test_shared_question_same_visitor_distinct_knowledge_tool_and_memory(self):
        a, b = self.connect(), self.connect(TWO)
        r, s = await asyncio.gather(a.ask(QUESTION), b.ask(QUESTION))
        self.assertEqual((r.text, s.text), ("今天九点开放。", "今天十一点开放。"))
        self.assertTrue(r.references and s.references and r.references != s.references)
        self.assertEqual(await b.delivered(r), "skipped")
        self.assertEqual(await asyncio.gather(a.delivered(r), b.delivered(s)), ["saved"]*2)
        self.assertEqual(await a.delivered(r), "skipped")
        self.assertIn("九点", (await a.ask(QUESTION, recall=True)).text)
        self.assertNotIn("九点", (await b.ask(QUESTION, recall=True)).text)
        self.assertEqual((await a.ask("走哪条路", tool="guide")).text, ONE)
        self.assertEqual((await b.ask("走哪条路", tool="guide")).text, TWO)
        other = self.connect(visitor="indigo")
        self.assertFalse((await other.ask(QUESTION, recall=True)).references)

    async def test_closed_anonymous_revoked_and_empty_role(self):
        a = self.connect(verified=False)
        reply = await a.ask(QUESTION)
        self.assertEqual(await a.delivered(reply), "skipped")
        for kw in (dict(recall=True), dict(tool="guide")):
            with self.assertRaisesRegex(Rejected, "forbidden"):
                await a.ask(QUESTION, **kw)
        self.assertFalse((await self.connect("studio-empty").ask(QUESTION)).references)
        a.close()
        with self.assertRaisesRegex(Rejected, "cancelled"):
            await a.ask(QUESTION)
        b = self.connect()
        reply = await b.ask(QUESTION)
        self.allowed = False
        with self.assertRaises(Rejected):
            await b.delivered(reply)
        self.allowed = True
        self.assertFalse((await b.ask(QUESTION, recall=True)).references)

    async def test_late_call_and_different_trace_do_not_speak_or_store(self):
        a = self.connect()
        got, release = asyncio.Event(), asyncio.Event()
        search = a.search.search

        async def late(*args, **kwargs):
            result = await search(*args, **kwargs)
            got.set()
            await release.wait()
            return result

        a.search.search = late
        task = asyncio.create_task(a.ask(QUESTION))
        await asyncio.wait_for(got.wait(), 2)
        a.interrupt()
        current = await a.ask("指路", tool="guide")
        release.set()
        with self.assertRaisesRegex(Rejected, "cancelled"):
            await task
        self.assertIs(a.pending[0], current)
        self.assertEqual(a.local.calls["answer"], 1)
        original = await search(a._context("old", 1), QUESTION)
        a.search.search = AsyncMock(return_value=original)
        with self.assertRaises(Rejected):
            await a.ask(QUESTION)
        self.assertEqual(a.local.calls["answer"], 1)

    async def test_all_eight_fay_switches_one_owner_per_turn(self):
        for i in range(8):
            a = self.connect(fay_persona=bool(i & 1), fay_tools=bool(i & 2), fay_dialogue=bool(i & 4))
            self.assertIn("Fay 人设" if i & 1 else "自有人设", (await a.ask("你好")).text)
            self.assertIn("九点", (await a.ask(QUESTION)).text)
            r = await a.ask("带路", tool="guide")
            self.assertEqual(r.speaker, "fay" if i & 4 else "local")
            self.assertEqual(a.fay.calls["persona"], 3 if i & 1 else 0)
            self.assertEqual(a.fay.calls["tool"], 1 if i & 2 else 0)
            self.assertEqual(a.local.calls["answer"], 0 if i & 4 else 3)
            self.assertEqual(a.fay.calls["answer"], 3 if i & 4 else 0)

    async def test_stores_owner_and_faq_fail_closed(self):
        with self.assertRaises(ValueError):
            await open_store(self.root / (ONE+"memory"), TWO, "memory", CharacterIndex())
        with self.assertRaises(ValueError):
            await open_store(self.root / (ONE+"memory"), ONE, "catalogue", CharacterIndex())
        a = self.connect()
        a.search.faq[QUESTION] = "未审核的错误答案"
        self.assertFalse((await a.ask(QUESTION)).references)
        b = self.connect(TWO)
        with self.assertRaises(Rejected):
            await b.search.search(a._context("wrong", 1), QUESTION)
        with self.assertRaises(ValueError):
            replace(a.binding, visitor="visitor:other")
        with self.assertRaises(Rejected):
            Dialogue(a.binding, b.policy, b.search, a.memory, a.local, a.fay, a.current)

    async def test_live_memory_path_swap_blocks_read_and_delivery_on_open_connections(self):
        a, b = self.connect(), self.connect(TWO)
        self.assertEqual(await b.delivered(await b.ask(QUESTION)), "saved")
        with patch.dict(a.memory.sdk.store.paths, {ONE: b.memory.sdk.store.paths[TWO]}):
            with self.assertRaisesRegex(Rejected, "forbidden"):
                await a.ask(QUESTION, recall=True)
            self.assertIsNone(a.pending)
            self.assertFalse(a.local.calls["answer"])
            self.assertEqual(await a.delivered(await a.ask(QUESTION)), "forbidden")
            self.assertIn("十一点", (await b.ask(QUESTION, recall=True)).text)
        with closing(sqlite3.connect(self.root / (TWO+"memory"))) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM documents").fetchone(), (1,))
        self.assertFalse((await a.ask(QUESTION, recall=True)).references)
        self.assertEqual(await a.delivered(await a.ask(QUESTION)), "saved")

    async def test_live_catalogue_swap_or_ambiguous_owner_blocks_faq_search_and_fay(self):
        a = self.connect()
        for path in (self.books[TWO].sdk.store.paths[TWO], a.memory.sdk.store.paths[ONE]):
            with patch.dict(a.search.sdk.store.paths, {ONE: path}):
                for fay in (True, False):
                    d = self.connect(fay_dialogue=fay)
                    for query in (QUESTION, "几点开放"):
                        with self.assertRaises(Rejected):
                            await d.ask(query)
                        self.assertIsNone(d.pending)
                        self.assertFalse(d.local.calls["answer"] + d.fay.calls["answer"])
        with closing(sqlite3.connect(self.root / (ONE+"catalogue"))) as db, db:
            db.execute("INSERT INTO lab_owner SELECT owner FROM lab_owner")
        with self.assertRaisesRegex(Rejected, "forbidden"):
            await a.ask(QUESTION)
        self.assertIn("十一点", (await self.connect(TWO).ask(QUESTION)).text)

    async def test_unapproved_content_in_bound_db_never_reaches_responder(self):
        a = self.connect()
        self.assertIn("九点", (await a.ask("几点开放")).text)
        with closing(sqlite3.connect(self.root / (ONE+"catalogue"))) as db, db:
            db.execute("UPDATE documents SET content='今天十一点开放。'")
        with self.assertRaisesRegex(Rejected, "unavailable"):
            await a.ask("几点开放")
        self.assertEqual(a.local.calls["answer"], 1)
        self.assertFalse((await a.ask(QUESTION)).references)

    async def test_timeouts_failures_and_forbidden_tools_have_no_second_responder(self):
        a = self.connect(fay_dialogue=True)
        for error in (TimeoutError(), RuntimeError("stub")):
            a.fay.answer = AsyncMock(side_effect=error)
            with self.assertRaises((Rejected, RuntimeError)):
                await a.ask(QUESTION)
            self.assertIsNone(a.pending)
        with self.assertRaises(Rejected):
            await a.ask(QUESTION, tool="pay")
        self.assertFalse(a.local.calls)
