"""Offline wire replays. No credentials, requests or real role configuration."""
import asyncio
import base64
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

from realtime_models import channel_for, SessionMismatch, SeedConnection, warm_qwen
from role_profiles import SEED_MODEL


class RealtimeChannelTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_metadata_preserved_without_copying_the_audio(self):
        event = dict(type="response.audio.delta", delta="AA==", response_id="r", _frame_at=12.345)
        raw = NS(receive=AsyncMock(side_effect=[event, {"missing":"type"}]))
        channel = channel_for(raw)
        observed = await channel.receive()
        self.assertIs(observed.payload, event)
        self.assertEqual(observed.response_id, "r")
        self.assertEqual(observed.payload["_frame_at"], 12.345)
        self.assertGreater(observed.received_at, 0)
        with self.assertRaises(ValueError):
            await channel.receive()

    async def test_qwen_wire_contract(self):
        raw = NS(send=AsyncMock())
        wire = channel_for(raw)
        await wire.update({"instructions":"demo"})
        await wire.append(bytes(640), history=True)
        await wire.submit_text("离线测试")
        await wire.respond()
        await wire.clear_input()
        await wire.cancel(owner="ignored")
        await wire.truncate("m", 271)
        await wire.tool_result("t", {"ok":True, "result":"完整"})
        await wire.respond(after_tools=True)
        calls = raw.send.await_args_list
        self.assertEqual([c.args[0] for c in calls], [
            "session.update", "input_audio_buffer.append", "conversation.item.create",
            "response.create", "input_audio_buffer.clear", "response.cancel",
            "conversation.item.truncate", "conversation.item.create", "response.create"])
        self.assertEqual(base64.b64decode(calls[1].kwargs["audio"]), bytes(640))
        self.assertTrue(calls[1].kwargs["history"])
        self.assertFalse(calls[3].kwargs or calls[5].kwargs)
        self.assertEqual(calls[6].kwargs, dict(item_id="m", content_index=0, audio_end_ms=271))
        self.assertEqual(json.loads(calls[7].kwargs["item"]["output"])["result"], "完整")
        self.assertEqual(calls[8].kwargs["response"]["tool_choice"], "none")

    async def test_duplex_stale_cancel_has_no_effect(self):
        native = SeedConnection()
        native.duplex = True
        native.rid = "fresh"
        native._send = AsyncMock()
        wire = channel_for(native)
        self.assertTrue(wire.owned_cancel and wire.native_input)
        await wire.cancel(owner="old")
        await wire.cancel(owner=None)
        self.assertEqual(native.rid, "fresh")
        await wire.abandon_tool("absent")
        with self.assertRaises(ValueError):
            await wire.submit_text("blocked")
        native._send.assert_not_awaited()
        await wire.cancel(owner="fresh")
        native._send.assert_awaited_once_with("response.cancel")
        with self.assertRaises(ValueError):
            warm_qwen(SEED_MODEL)

    async def test_provider_handles_tool_batching(self):
        native = SeedConnection()
        native.duplex = False
        native._send = AsyncMock()
        wire = channel_for(native)
        await wire.tool_result("first", dict(found=True))
        await wire.tool_result("second", dict(found=False))
        native._send.assert_not_called()
        await wire.respond(after_tools=True)
        items = native._send.await_args.kwargs["items"]
        self.assertEqual([item["call_id"] for item in items], ["first", "second"])
        self.assertFalse(native.tool_results)

    async def test_interrupt_during_tool_write_does_not_double_reply(self):
        started, finish = asyncio.Event(), asyncio.Event()
        async def send(*args, **kwargs):
            started.set()
            await finish.wait()
        raw = NS(send=AsyncMock(side_effect=send))
        channel = channel_for(raw)
        call = dict(call_id="t")
        task = asyncio.create_task(channel.answer_once(call, {"found":True}))
        await asyncio.wait_for(started.wait(), 1)
        self.assertFalse(await channel.answer_once(call, cancelled=True))
        finish.set()
        self.assertTrue(await task)
        raw.send.assert_awaited_once()

    async def test_seed_new_batch_is_not_cleared_by_a_delayed_write(self):
        native = SeedConnection()
        native.duplex = False
        started, release = asyncio.Event(), asyncio.Event()
        async def send(*args, **kwargs):
            started.set()
            await release.wait()
        native._send = AsyncMock(side_effect=send)
        wire = channel_for(native)
        await wire.tool_result("a", {})
        task = asyncio.create_task(wire.respond(after_tools=True))
        await asyncio.wait_for(started.wait(), 1)
        await wire.tool_result("b", {})
        release.set()
        await task
        self.assertEqual([x["call_id"] for x in native.tool_results], ["b"])
        self.assertEqual(native._send.await_args.kwargs["items"][0]["call_id"], "a")

    async def test_concurrent_close_and_late_send(self):
        old = NS(close=AsyncMock(), send=AsyncMock())
        fresh = NS(send=AsyncMock())
        self.assertIs(channel_for(old), channel_for(old))
        self.assertIsNot(channel_for(fresh), channel_for(old))
        await asyncio.gather(channel_for(old).close(), channel_for(old).close())
        with self.assertRaises(SessionMismatch):
            await channel_for(old).respond()
        old.close.assert_awaited_once()
        old.send.assert_not_awaited()
        await channel_for(fresh).respond()
        fresh.send.assert_awaited_once()
