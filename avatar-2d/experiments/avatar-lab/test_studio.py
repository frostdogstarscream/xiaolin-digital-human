import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from studio import Conflict, Manifest, Rejected, Studio, Visitor

FIRST, SECOND = "studio-amber", "studio-cyan"
VERIFIED = Visitor("violet", True, frozenset({"guide", "schedule", "consult"}))
ASK = "今天几点开放"


class StudioTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "studio"
        self.host = Studio(self.root)
        self.addAsyncCleanup(self.host.close)
        await self.host.boot()
        a, b = self.host.views()
        self.old = a["spec"]
        self.green = dict(self.old, model="seed-replay", voice="clear", mouth=81,
                          intro="第二版讲解员", articles=[[ASK, "下午七点开放。"]])
        self.a = self.host.connect(FIRST, VERIFIED, 1)
        self.b = self.host.connect(SECOND, VERIFIED, 1)

    async def test_independent_switch_rollback_ledger_and_restart(self):
        h = self.host
        first = await h.ask(self.a, ASK)
        other = await h.ask(self.b, ASK)
        self.assertIn("上午九点", first.text)
        self.assertIn("下午三点", other.text)
        self.assertEqual(await h.acknowledge(self.b, first.turn), "skipped")
        self.assertEqual(await h.acknowledge(self.b, other.turn), "saved")
        prepared = await h.stage(FIRST, self.green, 2)
        self.assertEqual(prepared["current"], 1)
        self.assertEqual(prepared["staged"], 2)
        self.assertEqual(self.a.pending[0], first)
        self.assertFalse(self.a.closed)
        before = h.views()[1]
        current = await h.change(FIRST, "activate", 3)
        self.assertEqual((current["current"], current["previous"]), (2, 1))
        self.assertTrue(self.a.closed)
        with self.assertRaises(Rejected):
            await h.acknowledge(self.a, first.turn)
        s = h.connect(FIRST, VERIFIED, 2)
        self.assertFalse((await h.ask(s, ASK, recall=True)).references)
        r = await h.ask(s, ASK)
        self.assertIn("七点", r.text)
        self.assertEqual(await h.acknowledge(s, r.turn), "saved")
        self.assertEqual(await h.acknowledge(s, r.turn), "skipped")
        recovery = await h.change(FIRST, "rollback", 4)
        self.assertEqual(recovery["spec"], self.old)
        self.assertTrue(s.closed)
        self.assertEqual(h.views()[1], before)
        self.assertIn("三点", (await h.ask(self.b, ASK, recall=True)).text)
        await h.change(FIRST, "stop", 5)
        self.assertFalse(self.b.closed)
        with self.assertRaises(Rejected):
            h.connect(FIRST, VERIFIED, 1)
        await h.close()
        new = Studio(self.root)
        self.addAsyncCleanup(new.close)
        await new.boot()
        self.assertEqual([v["running"] for v in new.views()], [False, True])
        await new.change(FIRST, "start", 6)
        s = new.connect(FIRST, VERIFIED, 1)
        self.assertIn("九点", (await new.ask(s, ASK)).text)
        self.assertIn("七点", (await new.ask(s, ASK, recall=True)).text)
        audit = new.state.events(FIRST)
        self.assertTrue(all(r["role"] == FIRST for r in audit))
        self.assertNotIn(ASK, json.dumps(audit, ensure_ascii=False))
        self.assertEqual(sum(r["operation"] == "rollback" for r in audit), 1)

    async def test_failed_build_and_pointer_update_do_not_change_live_role(self):
        h = self.host
        with patch.object(h.index, "embed", AsyncMock(side_effect=RuntimeError("model"))):
            with self.assertRaises(RuntimeError):
                await h.stage(FIRST, self.green, 2)
        self.assertIsNone(h.views()[0]["staged"])
        self.assertIn("九点", (await h.ask(self.a, ASK)).text)
        await h.stage(FIRST, self.green, 2)
        with patch.object(h.state, "_append", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaises(sqlite3.OperationalError):
                await h.change(FIRST, "activate", 3)
        self.assertEqual(h.views()[0]["current"], 1)
        self.assertIs(h.live[FIRST].sessions[self.a.session], self.a)
        self.assertIn("九点", (await h.ask(self.a, ASK)).text)
        await h.change(FIRST, "activate", 3)
        self.assertTrue(self.a.closed)

    async def test_concurrent_edits_fresh_versions_and_missing_store(self):
        h = self.host
        jobs = [h.stage(FIRST, dict(self.green, speed=s), 2) for s in [96, 105]]
        outcome = await asyncio.gather(*jobs, return_exceptions=True)
        self.assertEqual(sum(isinstance(v, Conflict) for v in outcome), 1)
        self.assertEqual(h.views()[0]["revision"], 3)
        _, book = h.state.version(FIRST, 2)
        file = h.state.file(book)
        with closing(sqlite3.connect(file)) as db, db:
            db.execute("UPDATE documents SET content='不可采用的值'")
        with self.assertRaises(ValueError):
            await h.change(FIRST, "activate", 3)
        self.assertIn("九点", (await h.ask(self.a, ASK)).text)
        file.unlink()
        with self.assertRaises(ValueError):
            await h.change(FIRST, "activate", 3)
        self.assertFalse(file.exists())
        self.assertFalse(self.b.closed)

    async def test_new_role_from_config_no_code_and_no_grants(self):
        h = self.host
        third = dict(self.green, role="studio-iris", name="鸢尾", look="iris",
                     wake="你好鸢尾", tools={}, articles=[], memory=False)
        row = await h.create(third)
        self.assertFalse(row["running"])
        await h.change(third["role"], "start", 1)
        session = h.connect(third["role"], VERIFIED, 1)
        self.assertIn("鸢尾", (await h.ask(session, "你好")).text)
        self.assertFalse((await h.ask(session, ASK)).references)
        for args in (dict(recall=True), dict(tool="guide")):
            with self.assertRaisesRegex(Rejected, "forbidden"):
                await h.ask(session, ASK, **args)
        with self.assertRaises(Conflict):
            await h.create(third)
        with self.assertRaises(Rejected):
            await h.stage(SECOND, self.green, 2)
        with self.assertRaises(Conflict):
            Studio(self.root)

    async def test_revoked_work_cannot_finish_after_switch_or_rollback(self):
        h = self.host
        await h.stage(FIRST, self.green, 2)
        started, resume = asyncio.Event(), asyncio.Event()

        async def late(*_):
            started.set()
            await resume.wait()
            return "旧会话"

        self.a.local.answer = late
        task = asyncio.create_task(h.ask(self.a, ASK))
        await asyncio.wait_for(started.wait(), 2)
        await h.change(FIRST, "activate", 3)
        await h.change(FIRST, "rollback", 4)
        resume.set()
        with self.assertRaises(Rejected):
            await task
        self.assertIsNone(self.a.pending)
        self.assertFalse(self.b.closed)

    async def test_manifest_and_rehearsal_boundaries(self):
        for change in (dict(role="studio-../oops"), dict(role="studio-xiaolin"),
                       dict(voice="unknown"), dict(speed=True), dict(mouth=140.01),
                       dict(memory=1), dict(name="范晓晴"), dict(plugin="/tmp/foo"),
                       dict(articles=[["题", "甲"], ["题？", "乙"]]),
                       dict(tools={"shell": "prohibited"}), dict(intro="file:///dev/null")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                Manifest.parse(dict(self.old, **change))
        for operation in ("deploy", "migrate", "approve", "publish"):
            with self.assertRaises(Rejected):
                await self.host.change(FIRST, operation, 2)
        for user in (Visitor("iris", True), Visitor("public", False, VERIFIED.tools)):
            session = self.host.connect(FIRST, user, 1)
            with self.assertRaises(Rejected):
                await self.host.ask(session, ASK, tool="guide")
        with self.assertRaises(Rejected):
            await self.host.ask(self.a, ASK, tool="consult")
        self.assertIn("西廊", (await self.host.ask(self.b, ASK, tool="consult")).text)

    async def test_resource_limit_and_revoked_handle(self):
        h = self.host
        sessions = [h.connect(FIRST, VERIFIED, 1) for _ in range(23)]
        with self.assertRaises(Conflict):
            h.connect(FIRST, VERIFIED, 1)
        for s in sessions:
            h.disconnect(s)
        self.assertEqual(h.views()[0]["sessions"], 1)
        with self.assertRaises(Rejected):
            await h.ask(sessions[-1], ASK)
        with self.assertRaises(Rejected):
            h.connect(FIRST, VERIFIED, True)

    async def test_damaged_draft_is_never_displayed_or_activated(self):
        h = self.host
        await h.stage(FIRST, self.green, 2)
        with h.state.db:
            h.state.db.execute("UPDATE versions SET digest='invalid' WHERE role=? AND version=2", (FIRST,))
        first, other = h.views()
        self.assertEqual(first["spec"], self.old)
        self.assertIsNone(first["next"])
        self.assertEqual(first["staged"], 2)
        self.assertEqual(h.state.history(FIRST)[0], dict(version=2, unavailable=True))
        with self.assertRaises(Conflict):
            await h.change(FIRST, "activate", 3)
        self.assertEqual(h.views(), [first, other])
        self.assertIn("九点", (await h.ask(self.a, ASK)).text)
        self.assertIn("三点", (await h.ask(self.b, ASK)).text)
        # A new verified draft can supersede the bad one. Its record is retained.
        staged = await h.stage(FIRST, dict(self.green, speed=88), 3)
        self.assertEqual(staged["staged"], 3)
        await h.change(FIRST, "activate", 4)
        self.assertTrue(h.state.history(FIRST)[1]["unavailable"])
        self.assertFalse(self.b.closed)

    async def test_unreadable_current_on_restart_can_return_to_last_valid_revision(self):
        h = self.host
        await h.stage(FIRST, self.green, 2)
        await h.change(FIRST, "activate", 3)
        first = h.connect(FIRST, VERIFIED, 2)
        with h.state.db:
            h.state.db.execute("UPDATE versions SET manifest=? WHERE role=? AND version=2", ("{", FIRST))
        with self.assertRaises(Rejected):
            h.connect(FIRST, VERIFIED, 2)
        self.assertIn("七点", (await h.ask(first, ASK)).text)
        self.assertIn("三点", (await h.ask(self.b, ASK)).text)
        await h.close()
        restarted = Studio(self.root)
        self.addAsyncCleanup(restarted.close)
        await restarted.boot()
        problem, other = restarted.views()
        self.assertIsNone(problem["spec"])
        self.assertIsNone(problem["digest"])
        self.assertFalse(problem["running"])
        self.assertTrue(other["running"])
        second = restarted.connect(SECOND, VERIFIED, 1)
        with self.assertRaises(Conflict):
            await restarted.change(FIRST, "start", problem["revision"])
        restored = await restarted.change(FIRST, "rollback", problem["revision"])
        self.assertEqual(restored["current"], 1)
        self.assertFalse(restored["running"])
        await restarted.change(FIRST, "start", restored["revision"])
        first = restarted.connect(FIRST, VERIFIED, 1)
        self.assertIn("九点", (await restarted.ask(first, ASK)).text)
        self.assertIn("三点", (await restarted.ask(second, ASK)).text)
        self.assertTrue(restarted.state.history(FIRST)[0]["unavailable"])

    async def test_missing_draft_does_not_reuse_knowledge_scope(self):
        h = self.host
        await h.stage(FIRST, self.green, 2)
        with h.state.db:
            h.state.db.execute("DELETE FROM versions WHERE role=? AND version=2", (FIRST,))
        self.assertEqual(h.state.history(FIRST)[0], dict(version=2, unavailable=True))
        replacement = await h.stage(FIRST, dict(self.green, speed=89), 3)
        self.assertEqual(replacement["staged"], 3)
        await h.change(FIRST, "activate", 4)
        self.assertTrue(self.a.closed)
        self.assertIn("七点", (await h.ask(h.connect(FIRST, VERIFIED, 3), ASK)).text)

    async def test_missing_historical_record_does_not_break_other_role_rollback(self):
        h = self.host
        await h.stage(FIRST, self.green, 2)
        await h.change(FIRST, "activate", 3)
        with h.state.db:
            h.state.db.execute("DELETE FROM versions WHERE role=? AND version=1", (FIRST,))
        self.assertEqual(h.state.history(FIRST)[1], dict(version=1, unavailable=True))
        with self.assertRaises(Conflict):
            await h.change(FIRST, "rollback", 4)
        row = h.views()[1]
        await h.stage(SECOND, dict(row["spec"], speed=88), row["revision"])
        await h.change(SECOND, "activate", row["revision"] + 1)
        restored = await h.change(SECOND, "rollback", row["revision"] + 2)
        self.assertEqual(restored["spec"], row["spec"])
        self.assertEqual(h.views()[0]["current"], 2)

    async def test_bad_ledger_only_blocks_its_own_restart(self):
        h = self.host
        ledger = h.state.file(h.state.row(FIRST)["ledger"])
        await h.close()
        ledger.unlink()
        restarted = Studio(self.root)
        self.addAsyncCleanup(restarted.close)
        await restarted.boot()
        self.assertEqual([v["running"] for v in restarted.views()], [False, True])
        self.assertEqual(restarted.state.events(FIRST)[0]["status"], "unavailable")
        self.assertFalse(ledger.exists())
