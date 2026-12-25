"""Exercise the disposable reader on two loopback sockets without a media service."""

import asyncio
import unittest

import rtc_marker_reader as marker
import rtc_trial_link
from rtc_trial_sequences import TurnFrames
from test_rtc_marker_reader import body
from rtc_marker_intervals import observe


async def mock_flow(namespace, arm, cap=300):
    mgr = namespace["MarkerConnector"]()
    mgr.select(arm)
    capture = []
    ready = asyncio.Event()
    complete = asyncio.Event()

    class Recorder(namespace["TurnFrames"]):
        def __init__(self, link):
            super().__init__()
            link.obs = self

        def report(self):
            complete.set()

    packets = [body(n, tick=(n * 1800) & 0xFFFFFFFF, ext=b"z" * 400) for n in range(cap)]

    async def mock_turn(reader, writer):
        for i in range(0, len(packets), 16):
            writer.write(b"".join(packets[i : i + 16]))
            await writer.drain()
            await asyncio.sleep(0.002)
        writer.close()

    async with await asyncio.start_server(mock_turn, "127.0.0.1", 0) as server:
        upstream = server.sockets[0].getsockname()[1]
        import socket

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        proxy = asyncio.create_task(
            namespace["serve_link"](
                "127.0.0.1",
                upstream,
                port,
                ready,
                capture,
                shape=True,
                observer=Recorder,
                calibrated=True,
                measure=True,
                connector=mgr,
            )
        )
        try:
            await asyncio.wait_for(ready.wait(), 2)
            r, w = await asyncio.open_connection("127.0.0.1", port)
            contents = await asyncio.wait_for(r.read(), 5)
            await asyncio.wait_for(complete.wait(), 2)
            w.close()
            await w.wait_closed()
            assert contents == b"".join(packets)
        finally:
            proxy.cancel()
            await asyncio.gather(proxy, return_exceptions=True)
    (link,) = capture
    wire = link.wire.snapshot(link.pauses)
    result = dict(
        frameTrace=[[n + 1, n * 20 + 20, n * 20 + 18, 1, n * 20 + 25] for n in range(cap)], frameOverflow=0
    )
    if arm:
        result["markerTicks"] = [(1800 * n) & 0xFFFFFF for n in range(cap)]
    attempt = dict(marker_reader=[link.pressure], wires=[wire], streams=[link.obs.snapshot()], result=result)
    obs, parts = observe(attempt, arm)
    return obs, parts, wire["read"], wire["drained"]


class MarkerFlow(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_loopback(self):
        import inspect

        # Use the same time as WireStats without altering the original shaper module.
        source = inspect.getsource(rtc_trial_link.serve_link)
        import rtc_marker_package as pack

        scope = dict(vars(rtc_trial_link), TurnFrames=TurnFrames, MarkerConnector=marker.MarkerConnector)
        exec(pack.mark_writes(source), scope)
        for arm in (0, 1):
            obs, rows, read, drained = await mock_flow(scope, arm)
            self.assertEqual(read, 124800)
            self.assertEqual(drained, read)
            self.assertEqual(obs["status"], "measured" if arm else "absent")
            self.assertEqual(obs.get("matched"), 300 if arm else None)
            self.assertEqual(len(rows), 299 if arm else 0)
