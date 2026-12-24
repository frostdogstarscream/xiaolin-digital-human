"""Same transport object, different visit. No stale events or double teardown."""
import asyncio
import gc
import weakref
from collections import Counter
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

from session_lifecycle import ConnectionOwner, CloseOnce, start_reader, follow, cancel_children
from test_session_lifecycle import session
from voice_only import AudioConversation


class ConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_audio_session_cleanup_retains_no_visitors(self):
        refs = []
        provider_count = 0
        class Port:
            async def close(self):
                nonlocal provider_count
                provider_count += 1
        for i in range(200):
            owner = AudioConversation("studio-amber" if i%2 else "studio-cyan", "离线", Port, Port)
            owner.provider = Port()
            refs.append((weakref.ref(owner), weakref.ref(owner.provider)))
            await owner.close()
            del owner
        await asyncio.sleep(0)
        gc.collect()
        self.assertEqual(provider_count, 200)
        self.assertFalse(any(s() or p() for s, p in refs))

    async def test_scheduled_reader_cannot_start_with_reused_socket(self):
        owner = ConnectionOwner()
        owner.closed = False
        owner.receive_provider = AsyncMock()
        conn = owner.provider = NS()
        token = owner.connection_token
        task = start_reader(owner, conn)
        owner.provider = None
        owner.provider = conn
        self.assertFalse(owner.owns_connection(token))
        await task
        owner.receive_provider.assert_not_awaited()
        await start_reader(owner, conn)
        owner.receive_provider.assert_awaited_once_with(conn)

    async def test_gateway_late_receive_and_late_failure_are_ignored(self):
        for error in (False, True):
            s = session()
            paused, resume = asyncio.Event(), asyncio.Event()
            async def late():
                paused.set()
                await resume.wait()
                if error:
                    raise RuntimeError("old reader")
                return dict(type="provider_warning", error=dict(message="old"))
            provider = s.provider = NS(receive=late, close=AsyncMock())
            task = start_reader(s, provider)
            await asyncio.wait_for(paused.wait(), 1)
            s.provider = None
            s.provider = provider
            resume.set()
            await asyncio.wait_for(task, .5)
            s.dlog.log_event.assert_not_called()
            s.ws.send_json.assert_not_awaited()
            provider.close.assert_not_called()
            await s.close()
            provider.close.assert_awaited_once()

    async def test_headless_late_packet_cannot_start_a_turn_after_readoption(self):
        paused, resume = asyncio.Event(), asyncio.Event()
        async def late():
            paused.set()
            await resume.wait()
            return dict(type="response.created", response={"id":"reused"})
        s = AudioConversation("studio-amber", "琥珀", AsyncMock(), AsyncMock())
        conn = s.provider = NS(receive=late, close=AsyncMock())
        s.awake = True
        task = asyncio.create_task(s.receive())
        await asyncio.wait_for(paused.wait(), 1)
        s.provider = conn
        resume.set()
        self.assertFalse(await task)
        self.assertIsNone(s.response)
        self.assertEqual(s.voice_queue_depth(), 0)
        await s.close()

    async def test_many_shutdown_waiters_do_not_abandon_teardown(self):
        gate = CloseOnce()
        owner = NS(closed=False, background=set())
        started, finish = asyncio.Event(), asyncio.Event()
        counts = Counter()
        children = [follow(owner, asyncio.Event().wait(), counts) for _ in range(20)]
        async def cleanup():
            counts["shutdown"] += 1
            started.set()
            await finish.wait()
            await cancel_children(owner.background, counts)
        waiters = [asyncio.create_task(gate.run(owner, cleanup)) for _ in range(50)]
        await asyncio.wait_for(started.wait(), 1)
        waiters[0].cancel()
        late = follow(owner, asyncio.Event().wait(), counts)
        finish.set()
        await asyncio.wait_for(asyncio.gather(*waiters,return_exceptions=True), 1)
        await gate.run(owner, cleanup)
        self.assertEqual(counts, {"shutdown":1})
        self.assertTrue(all(t.cancelled() for t in children + [late]))
        self.assertFalse(owner.background)
