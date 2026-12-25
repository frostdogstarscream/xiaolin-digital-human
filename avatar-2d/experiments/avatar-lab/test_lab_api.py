import asyncio
import json
from pathlib import Path
import tempfile
import unittest
import aiohttp

from lab_api import pose_data
from web_host import Loopback, MAX_BYTES

A, B = "studio-amber", "studio-cyan"


class ApiTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = Loopback(self.root)
        self.addAsyncCleanup(self.app.close)
        url = await self.app.start()
        self.auth = {"Origin": self.app.origin, "X-Studio": url.split("#")[1]}
        self.http = aiohttp.ClientSession(trust_env=False)
        self.serial = 0
        self.addAsyncCleanup(self.http.close)

    async def call(self, op, payload=None, status=200, **options):
        headers = dict(self.auth)
        headers.update(options.pop("headers", {}))
        if "data" not in options:
            options["json"] = {} if payload is None else payload
        async with self.http.post(self.app.origin+"/api/"+op, headers=headers, **options) as r:
            value = await r.json()
            self.assertEqual(r.status, status, (op, value.get("error")))
            self.assertIn("no-store", r.headers["Cache-Control"])
            self.assertNotIn(self.app.proof, json.dumps(value))
            return value

    async def connect(self, role=A, version=1, profile="host"):
        body = await self.call("connect", dict(role=role, version=version, profile=profile))
        return dict(role=role, version=version, ticket=body["ticket"])

    async def question(self, scope, q="今天几点开放", *, recall=False, tool=None, status=200):
        self.serial += 1
        return await self.call("ask", dict(scope, question=q, recall=recall, tool=tool,
                                           serial=self.serial), status)

    async def test_local_origin_only_and_no_passive_access(self):
        self.assertTrue(self.app.origin.startswith("http://127.0.0.1:"))
        async with self.http.get(self.app.origin+"/api/snapshot") as r:
            self.assertEqual(r.status, 404)
            self.assertNotIn("Access-Control-Allow-Origin", r.headers)
        for change in ({"X-Studio": "guess"}, {"Origin": "null"}, {"Origin": "http://localhost"},
                       {"Host": "example.test"}, {"Sec-Fetch-Site": "cross-site"},
                       {"Content-Type": "text/plain"}):
            await self.call("snapshot", status=403, headers=change)
        await self.call("snapshot?x=1", status=403)
        await self.call("snapshot", status=400, data='{"a":1,"a":2}',
                        headers={"Content-Type": "application/json"})
        await self.call("snapshot", {"a": "a"*MAX_BYTES}, 413)
        for op in ("publish", "approve", "deploy", "shell", "upload", "read"):
            await self.call(op, status=403)
        async with self.http.get(self.app.origin+"/fixtures.json") as r:
            self.assertEqual(r.status, 404)

    async def watch(self, scope, *, proof=None, accepted=True):
        ws = await self.http.ws_connect(self.app.origin+"/watch", origin=self.app.origin)
        self.addAsyncCleanup(ws.close)
        await ws.send_json({"proof": proof if proof is not None else self.app.proof, "scope": scope})
        if accepted:
            self.assertEqual(await ws.receive_str(timeout=2), "ready")
        else:
            self.assertEqual((await ws.receive(timeout=2)).type, aiohttp.WSMsgType.CLOSE)
        return ws

    async def test_monitor_exact_live_scope_and_read_only_channel(self):
        for origin in (None, "null", "http://localhost"):
            with self.assertRaises(aiohttp.WSServerHandshakeError) as exc:
                await self.http.ws_connect(self.app.origin+"/watch", origin=origin)
            self.assertEqual(exc.exception.status, 403)
        a = await self.connect()
        await self.watch(a, proof="wrong", accepted=False)
        for invalid in (dict(a, version=True), dict(a, role=B), dict(a, ticket="other"),
                        dict(a, version=2), dict(a, profile="host"), [], None):
            await self.watch(invalid, accepted=False)
        ws = await self.watch(a)
        await self.watch(a, accepted=False)
        self.assertEqual(len(self.app.listening), 1)
        await ws.send_json({"op": "stop", "role": A})
        self.assertEqual((await ws.receive(timeout=2)).type, aiohttp.WSMsgType.CLOSE)
        self.assertIn("九点", (await self.question(a))["text"])
        self.assertFalse(self.app.listening)

    async def test_monitor_does_not_extend_life_or_cross_sessions(self):
        a, second, b = await self.connect(), await self.connect(), await self.connect(B)
        lease = self.app.api.leases[a["ticket"]]
        # Windows may assign identical monotonic ticks to adjacent opens.
        lease.expires -= 10
        deadline = lease.expires
        first, another, different = await self.watch(a), await self.watch(second), await self.watch(b)
        self.assertEqual(lease.expires, deadline)
        self.app.api.expire(deadline)
        self.assertEqual((await first.receive(timeout=2)).type, aiohttp.WSMsgType.CLOSE)
        await self.watch(a, accepted=False)
        self.assertIn("九点", (await self.question(second))["text"])
        await self.call("disconnect", second)
        self.assertEqual((await another.receive(timeout=2)).type, aiohttp.WSMsgType.CLOSE)
        self.assertIn("三点", (await self.question(b))["text"])
        self.assertEqual(len(self.app.listening), 1)
        await different.close()

    async def test_monitor_stop_retirement_and_host_cleanup(self):
        a, b = await self.connect(), await self.connect(B)
        a_ws, b_ws = await self.watch(a), await self.watch(b)
        pending = await self.http.ws_connect(self.app.origin+"/watch", origin=self.app.origin)
        self.addAsyncCleanup(pending.close)
        row = (await self.call("snapshot"))["roles"][0]
        await self.call("stop", dict(role=A, revision=row["revision"]))
        self.assertEqual((await a_ws.receive(timeout=2)).type, aiohttp.WSMsgType.CLOSE)
        self.assertIn("三点", (await self.question(b))["text"])
        closing = asyncio.create_task(self.app.close())
        for ws in (pending, b_ws):
            self.assertEqual((await ws.receive(timeout=2)).type, aiohttp.WSMsgType.CLOSE)
        await asyncio.wait_for(closing, 3)
        self.assertFalse(self.app.monitors)
        self.assertFalse(self.app.listening)

    async def test_access_granted_by_host_only(self):
        original = await self.call("snapshot")
        self.assertEqual(len(original["roles"]), 2)
        for extra in ({"verified": True}, {"grants": ["tool:consult"]}, {"subject": "host"}):
            await self.call("connect", dict(role=A, profile="kiosk", version=1, **extra), 400)
        await self.call("connect", dict(role=A, profile="other", version=1), 403)
        await self.call("connect", dict(role=A, profile="host", version=True), 403)
        kiosk = await self.connect(profile="kiosk")
        guest = await self.connect(profile="guest")
        full = await self.connect()
        for s in (guest, full):
            self.assertEqual((await self.question(s, tool="guide"))["source"], "tool")
        await self.question(kiosk, tool="guide", status=403)
        await self.question(kiosk, recall=True, status=403)
        await self.question(guest, tool="schedule", status=403)
        await self.question(full, tool="consult", status=403)
        await self.question(dict(full, role=B), status=409)
        await self.question(dict(full, version=2), status=409)
        await self.question(dict(full, ticket="random"), status=409)
        await self.question(full, q="https://example.test", status=400)
        await self.question(full, q="小霖", status=400)
        await self.question(full, q="  ", status=400)

    async def test_acknowledged_only_own_memory_and_filtered_events(self):
        a, b, visitor = await self.connect(), await self.connect(B), await self.connect(profile="guest")
        first = await self.question(a)
        await self.call("interrupt", dict(a, serial=self.serial))
        receipt = await self.call("delivered", dict(a, turn=first["turn"]))
        self.assertEqual(receipt["status"], "skipped")
        self.assertEqual((await self.question(a, recall=True))["citations"], 0)
        second = await self.question(a)
        self.assertIn("九点", second["text"])
        self.assertIn("三点", (await self.question(b))["text"])
        self.assertEqual((await self.call("delivered", dict(b, turn=second["turn"])))["status"], "skipped")
        for action in ["saved", "skipped"]:
            result = await self.call("delivered", dict(a, turn=second["turn"]))
            self.assertEqual(result["status"], action)
        self.assertIn("九点", (await self.question(a, recall=True))["text"])
        for profile in (b, visitor):
            self.assertFalse((await self.question(profile, recall=True))["citations"])
        data = await self.call("details", {"role": A})
        self.assertTrue(all(e["role"] == A for e in data["events"]))
        self.assertNotIn("几点", json.dumps(data, ensure_ascii=False))
        self.assertNotIn(a["ticket"], json.dumps(data))
        self.app.api.expire(float("inf"))
        await self.question(a, status=409)
        self.assertEqual(sum(r["sessions"] for r in (await self.call("snapshot"))["roles"]), 0)

    async def test_staged_change_rollback_lease_and_revision_conflict(self):
        a, b = await self.connect(), await self.connect(B)
        first = (await self.call("snapshot"))["roles"][0]
        new = dict(first["spec"], look="iris", voice="clear", articles=[["今天几点开放", "五点开馆。"]])
        body = dict(role=A, revision=first["revision"], spec=new)
        staged = await self.call("stage", body)
        self.assertIn("九点", (await self.question(a))["text"])
        await self.call("stage", body, 409)
        switched = await self.call("activate", dict(role=A, revision=staged["revision"]))
        await self.question(a, status=409)
        new_session = await self.connect(version=2)
        self.assertIn("五点", (await self.question(new_session))["text"])
        restored = await self.call("rollback", dict(role=A, revision=switched["revision"]))
        self.assertEqual(restored["digest"], first["digest"])
        await self.question(new_session, status=409)
        self.assertEqual(len((await self.call("details", dict(role=A)))["versions"]), 2)
        stopped = await self.call("stop", dict(role=A, revision=restored["revision"]))
        self.assertFalse(stopped["running"])
        await self.call("connect", dict(role=A, profile="host", version=1), 403)
        await self.call("start", dict(role=A, revision=stopped["revision"]))
        self.assertIn("三点", (await self.question(b))["text"])

    async def test_new_fictional_role_unknown_components_and_read_only_gates(self):
        row = (await self.call("snapshot"))["roles"][0]
        role = "studio-iris"
        new = dict(row["spec"], role=role, name="鸢尾", wake="你好鸢尾", look="iris",
                   intro="我是自然馆的虚构搭档。", articles=[], tools={})
        for wrong in (dict(new, role="studio-peizong"), dict(new, voice="live"),
                      dict(new, model="production"), dict(new, port=6445), dict(new, data="x"),
                      dict(new, name="小霖"), dict(new, tools={"console": "外部"})):
            await self.call("create", {"spec": wrong}, 400)
        created = await self.call("create", {"spec": new})
        self.assertFalse(created["running"])
        await self.call("start", dict(role=role, revision=1))
        client = await self.connect(role)
        self.assertEqual((await self.question(client))["citations"], 0)
        self.assertIn("鸢尾", (await self.question(client, "你好"))["text"])
        before = await self.call("snapshot")
        report = await self.call("rehearse")
        self.assertEqual(len(report["steps"]), 6)
        self.assertTrue(report["fault_rollback"])
        self.assertEqual(await self.call("snapshot"), before)
        await self.call("disconnect", client)
        await self.question(client, status=409)

    async def test_pinned_sample_and_stopped_session_cleanup(self):
        self.assertEqual(len(pose_data()["points"]), 93)
        broken = self.root / "untrusted.json"
        broken.write_text("{}")
        with self.assertRaises(ValueError):
            pose_data(broken)
        await self.connect()
        await self.call("exit", {"publish": True}, 403)
        self.assertFalse(self.app.stop.is_set())
        await self.call("exit")
        self.assertTrue(self.app.stop.is_set())

    async def test_present_is_scoped_to_one_live_turn_and_is_not_delivery(self):
        a, sibling, b = await self.connect(), await self.connect(), await self.connect(B)
        one, two = await self.question(a), await self.question(b)

        async def show(scope, answer):
            return (await self.call("present", dict(scope, turn=answer["turn"])))["show"]

        self.assertTrue(await show(a, one))
        self.assertTrue(await show(a, one))
        for other in (sibling, b, dict(a, role=B), dict(a, version=2), dict(a, version=True)):
            self.assertFalse(await show(other, one))
        self.assertFalse(await show(a, two))
        self.assertFalse(any(e["operation"] == "delivery" for e in self.app.host.state.events(A)))
        newer = await self.question(a)
        self.assertFalse(await show(a, one))
        self.assertTrue(await show(a, newer))
        await self.call("interrupt", dict(a, serial=self.serial))
        self.assertFalse(await show(a, newer))
        delayed = await self.question(sibling)
        stopped = await self.call("stop", dict(role=A, revision=2))
        self.assertFalse(await show(sibling, delayed))
        await self.call("start", dict(role=A, revision=stopped["revision"]))
        self.assertFalse(await show(sibling, delayed))
        self.assertTrue(await show(b, two))
        ack = dict(b, turn=two["turn"])
        self.assertEqual((await self.call("delivered", ack))["status"], "saved")
        self.assertFalse(await show(b, two))
        self.assertEqual((await self.call("delivered", ack))["status"], "skipped")

    async def test_cancel_order_and_idempotent_close(self):
        first = await self.connect()
        payload = dict(first, question="今天几点开放", recall=False, tool=None)
        await self.call("interrupt", dict(first, serial=1))
        await self.call("ask", dict(payload, serial=1), 409)
        answer = await self.call("ask", dict(payload, serial=2))
        await self.call("interrupt", dict(first, serial=1), 409)
        await self.call("ask", dict(payload, serial=2), 409)
        delivery = await self.call("delivered", dict(first, turn=answer["turn"]))
        self.assertEqual(delivery["status"], "saved")
        await self.call("disconnect", dict(first, role=B), 409)
        await self.call("stop", dict(role=A, revision=2))
        await self.call("disconnect", first)
        await self.call("disconnect", first)


if __name__ == "__main__":
    unittest.main()
