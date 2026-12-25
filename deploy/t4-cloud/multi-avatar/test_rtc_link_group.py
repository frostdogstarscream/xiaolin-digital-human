import asyncio
from functools import partial
import unittest

from rtc_link_group import supervise_links


class LinkGroupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ready = asyncio.Event()
        self.stop = asyncio.Event()
        self.opened = []
        self.closed = []

    async def listener(self, name, event):
        self.opened.append(name)
        try:
            event.set()
            await asyncio.Future()
        finally:
            for _ in range(name):
                await asyncio.sleep(0)
            self.closed.append(name)

    async def run_group(self, extra=(), **kwargs):
        services = [partial(self.listener, i) for i in range(6)]
        await supervise_links(services + list(extra), self.stop, self.ready.set, **kwargs)

    def all_closed(self):
        self.assertEqual(self.opened, list(range(6)))
        self.assertCountEqual(self.closed, self.opened)

    async def test_discarding_first_cancel_is_not_a_release_barrier(self):
        # Model the old worker without closing a loop with outstanding tasks.
        tasks = [asyncio.create_task(self.listener(i, asyncio.Event())) for i in range(6)]
        first = asyncio.gather(*tasks)
        await asyncio.sleep(0)
        try:
            for task in tasks:
                task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            self.assertTrue(any(not task.done() for task in tasks))
        finally:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.all_closed()

    async def test_waits_for_every_listener_without_touching_siblings(self):
        other = asyncio.create_task(self.stop_elsewhere())
        try:
            job = asyncio.create_task(self.run_group())
            await asyncio.wait_for(self.ready.wait(), 2)
            self.stop.set()
            await job
            self.all_closed()
            self.assertFalse(other.done())
        finally:
            other.cancel()
            await asyncio.gather(other, return_exceptions=True)

    async def stop_elsewhere(self):
        await asyncio.Future()

    async def test_owner_cancel(self):
        job = asyncio.create_task(self.run_group())
        await asyncio.wait_for(self.ready.wait(), 2)
        job.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await job
        self.all_closed()

    async def test_immediate_bind_failure_is_propagated(self):
        async def failed(event):
            raise OSError("bind")

        with self.assertRaisesRegex(OSError, "bind"):
            await self.run_group([failed])
        self.assertFalse(self.ready.is_set())
        self.all_closed()

    async def test_listener_lost_after_ready(self):
        async def failed(event):
            event.set()
            await self.ready.wait()
            raise ConnectionResetError("lost")

        with self.assertRaisesRegex(ConnectionResetError, "lost"):
            await self.run_group([failed])
        self.all_closed()

    async def test_signal_before_start(self):
        self.stop.set()
        await self.run_group()
        self.assertEqual(self.opened, [])
        self.assertFalse(self.ready.is_set())

    async def test_stop_during_start(self):
        async def pending(event):
            self.stop.set()
            await asyncio.Future()

        await self.run_group([pending])
        self.assertFalse(self.ready.is_set())
        self.all_closed()

    async def test_unsignalled_start(self):
        async def pending(event):
            await asyncio.Future()

        with self.assertRaises(asyncio.TimeoutError):
            await supervise_links([pending], self.stop, self.ready.set, startup=.01)
        self.assertFalse(self.ready.is_set())

    async def test_runtime_limit(self):
        with self.assertRaises(asyncio.TimeoutError):
            await self.run_group(lifetime=.01)
        self.assertTrue(self.ready.is_set())
        self.all_closed()

    async def test_empty_or_unexpected_return(self):
        async def returned(event):
            event.set()

        with self.assertRaises(ValueError):
            await supervise_links([], self.stop, self.ready.set)
        with self.assertRaisesRegex(RuntimeError, "returned early"):
            await self.run_group([returned])
        self.assertFalse(self.ready.is_set())
        self.all_closed()

    async def test_early_child_cancellation(self):
        async def gone(event):
            raise asyncio.CancelledError

        with self.assertRaisesRegex(RuntimeError, "cancelled early"):
            await self.run_group([gone])
        self.all_closed()

    async def test_teardown_error_reported_after_others_exit(self):
        async def slow_error(event):
            event.set()
            try:
                await asyncio.Future()
            finally:
                raise OSError("teardown")

        job = asyncio.create_task(self.run_group([slow_error]))
        await asyncio.wait_for(self.ready.wait(), 2)
        self.stop.set()
        with self.assertRaisesRegex(OSError, "teardown"):
            await job
        self.all_closed()

    async def test_six_real_loopback_sockets_exit_with_a_client_still_connected(self):
        from unittest.mock import patch
        from rtc_trial_link import serve_link

        # Observe the OS-assigned listener ports, without selecting a fixed port.
        created = []
        create_server = asyncio.start_server

        async def start(*args, **kwargs):
            server = await create_server(*args, **kwargs)
            created.append(server)
            return server

        peers = set()
        finished = asyncio.Event()

        async def echo(reader, writer):
            try:
                writer.write(await reader.readexactly(1))
                await writer.drain()
                await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()
                finished.set()

        def accept(reader, writer):
            peers.add(asyncio.create_task(echo(reader, writer)))

        async with await create_server(accept, "127.0.0.1", 0) as backend:
            port = backend.sockets[0].getsockname()[1]

            def link(ready):
                return serve_link("127.0.0.1", port, 0, ready, [], shape=False)

            with patch.object(asyncio, "start_server", new=start):
                job = asyncio.create_task(supervise_links([link]*6, self.stop, self.ready.set))
                writer = None
                try:
                    await asyncio.wait_for(self.ready.wait(), 3)
                    self.assertEqual(len(created), 6)
                    reader, writer = await asyncio.open_connection(
                        "127.0.0.1", created[-1].sockets[0].getsockname()[1])
                    writer.write(b"x")
                    await writer.drain()
                    self.assertEqual(await asyncio.wait_for(reader.readexactly(1), 3), b"x")
                    self.stop.set()
                    await asyncio.wait_for(job, 3)
                    self.assertTrue(all(not item.is_serving() for item in created))
                    self.assertEqual(await asyncio.wait_for(reader.read(), 3), b"")
                    await asyncio.wait_for(finished.wait(), 3)
                finally:
                    self.stop.set()
                    if writer:
                        writer.close()
                        await writer.wait_closed()
                    await asyncio.wait_for(job, 3)
                    await asyncio.wait_for(asyncio.gather(*peers), 3)


if __name__ == "__main__":
    unittest.main()
