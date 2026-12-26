"""A synthetic provider may reject an account immediately after session.created."""
import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import provider
from realtime_models import ModelBinding


def link(events):
    return SimpleNamespace(closed=False, response_headers={}, send=AsyncMock(), close=AsyncMock(),
                           recv=AsyncMock(side_effect=[json.dumps(e) for e in events] + [EOFError()]))


class HandshakeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.binding = ModelBinding('peizong', provider.MODEL)
        self.rejected = dict(code="Arrearage", message="synthetic-private-message",
                             request_id="opaque-test-request", detail={"text": "do not log"})

    def peer(self):
        return provider.QwenConnection(model=self.binding.model, voice=self.binding.voice)

    async def test_flat_and_nested_denials_are_safe_before_any_audio(self):
        for event in (self.rejected, dict(type="error", **self.rejected),
                      dict(type="error", error=self.rejected),
                      dict(type="error", error=dict(self.rejected, code="arrearage"))):
            sock = link([event])
            with self.subTest(keys=list(event)):
                conn = self.peer()
                conn.ws = sock
                with self.assertRaises(provider.ProviderError) as ctx:
                    await conn.receive()
                self.assertEqual(ctx.exception.error_code, "Arrearage")
                self.assertEqual(ctx.exception.raw_error, {"code": "Arrearage"})
                self.assertNotIn("synthetic-private", repr(ctx.exception))
                self.assertNotIn("opaque-test-request", repr(ctx.exception))
                self.assertEqual(sock.recv.await_count, 1)
                sock.send.assert_not_awaited()

    async def test_one_dial_and_one_close_on_borrowed_and_fresh_connections(self):
        for borrowed, preflight in ((False, False), (True, False), (False, True)):
            with self.subTest(borrowed=borrowed, preflight=preflight):
                sock = link([{"type": "session.created"}, self.rejected])
                conn, warm = self.peer(), self.peer()
                with patch.object(provider, "api_key", return_value="test"), patch.object(
                        provider, "ws_connect", new=AsyncMock(return_value=sock)) as dial:
                    if borrowed:
                        await warm.open_link()
                        self.assertTrue(conn.take_link(warm))
                    with self.assertRaises(provider.ProviderError) as ctx:
                        await self.binding.connect(conn, preflight=preflight)
                    self.assertEqual(ctx.exception.error_code, "Arrearage")
                    await asyncio.gather(conn.close(), warm.close())
                    dial.assert_awaited_once()
                    sock.close.assert_awaited_once()
                    self.assertEqual(sock.recv.await_count, 2)
                    self.assertEqual([json.loads(call.args[0])["type"] for call in sock.send.await_args_list],
                                     ["session.update"])

    async def test_reject_on_first_frame_closes_without_updating(self):
        sock = link([self.rejected])
        with patch.object(provider, "api_key", return_value="test"), patch.object(
                provider, "ws_connect", new=AsyncMock(return_value=sock)) as dial:
            with self.assertRaises(provider.ProviderError) as ctx:
                await self.peer().open_link()
            self.assertEqual(ctx.exception.error_code, "Arrearage")
            sock.send.assert_not_awaited()
            sock.close.assert_awaited_once()
            dial.assert_awaited_once()

    async def test_close_error_cannot_turn_denial_into_a_borrowed_retry(self):
        sock = link([{"type": "session.created"}, self.rejected])
        sock.close.side_effect = OSError("fixture cleanup failure")
        warm, conn = self.peer(), self.peer()
        with patch.object(provider, "api_key", return_value="test"), patch.object(
                provider, "ws_connect", new=AsyncMock(return_value=sock)) as dial:
            await warm.open_link()
            self.assertTrue(conn.take_link(warm))
            with self.assertRaises(provider.ProviderAccountError):
                await self.binding.connect(conn)
            dial.assert_awaited_once()
            sock.close.assert_awaited_once()
            self.assertIsNone(conn.ws)

    async def test_cancellation_while_closing_is_not_swallowed(self):
        sock = link([self.rejected])
        sock.close.side_effect = asyncio.CancelledError()
        conn = self.peer()
        with patch.object(provider, "api_key", return_value="test"), patch.object(
                provider, "ws_connect", new=AsyncMock(return_value=sock)):
            with self.assertRaises(asyncio.CancelledError):
                await conn.open_link()
        self.assertIsNone(conn.ws)

    async def test_stalled_close_only_aborts_the_rejected_socket(self):
        conn = self.peer()
        rejected = link([self.rejected])
        other = link([])
        rejected.transport = unittest.mock.Mock()
        other.transport = unittest.mock.Mock()

        async def stuck():
            # Simulate a replacement arriving while clean shutdown is blocked.
            conn.ws = other
            await asyncio.Event().wait()

        rejected.close.side_effect = stuck
        conn.ws = rejected
        with self.assertRaises(provider.ProviderAccountError):
            await asyncio.wait_for(conn.connect(), 1.25)
        self.assertIs(conn.ws, other)
        rejected.transport.abort.assert_called_once()
        other.transport.abort.assert_not_called()
        other.close.assert_not_awaited()

    async def test_replacement_installed_during_first_frame_close_is_not_closed_twice(self):
        denied, other = link([self.rejected]), link([])
        conn = self.peer()

        async def swap():
            conn.ws = other

        denied.close.side_effect = swap
        with patch.object(provider, "api_key", return_value="test"), patch.object(
                provider, "ws_connect", new=AsyncMock(return_value=denied)):
            with self.assertRaises(provider.ProviderAccountError):
                await conn.connect()
        denied.close.assert_awaited_once()
        other.close.assert_not_awaited()
        self.assertIs(conn.ws, other)

    async def test_unrelated_status_or_text_cannot_forge_denial(self):
        events = [{"type": "response.audio.delta", "code": "Arrearage", "delta": "AA=="},
                  {"message": "Arrearage", "code": "200"},
                  {"type": "session.updated", "session": {"code": "Arrearage"}}]
        conn = self.peer()
        conn.ws = link(events)
        self.assertEqual([await conn.receive() for _ in events], events)
