"""Rehearse account denial over loopback WebSockets, without provider traffic."""
import asyncio
import json
import platform
import time
from unittest.mock import patch

import websockets
from websockets.legacy.server import serve

import provider
import realtime_models


async def attempt(scenario, borrowed):
    denied = {"code": "Arrearage", "message": "private-fixture"}
    connections, updates = [], []
    sent = None

    async def handle(ws):
        nonlocal sent
        connections.append(1)
        if scenario == "before":
            sent = time.perf_counter()
            await ws.send(json.dumps(denied))
        else:
            await ws.send(json.dumps({"type": "session.created"}))
            request = json.loads(await asyncio.wait_for(ws.recv(), 2))
            updates.append(request["type"])
            assert request["session"]["voice"] == "fixture"
            if scenario in ("ok", "late"):
                await ws.send(json.dumps({"type": "session.updated",
                                          "session": {"voice": "fixture", "model": provider.MODEL}}))
            if scenario != "ok":
                sent = time.perf_counter()
                event = {"type": "error", "error": denied} if scenario == "nested" else denied
                await ws.send(json.dumps(event))
        # The receiver must not wait for an abnormal close to discover denial.
        await asyncio.wait_for(ws.wait_closed(), 2)

    async with serve(handle, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        with patch.object(provider, "URL", f"ws://127.0.0.1:{port}/fixture?model=stub"), \
                patch.object(provider, "api_key", return_value="offline"), \
                patch.object(realtime_models, "voice_for", return_value="fixture"):
            binding = realtime_models.ModelBinding("fixture", provider.MODEL)
            options = dict(model=provider.MODEL, voice=binding.voice, tools=[])
            warm = provider.QwenConnection(**options)
            conn = provider.QwenConnection(**options)
            accepted = False
            observed = None
            try:
                if borrowed:
                    await warm.open_link()
                    assert conn.take_link(warm)
                await binding.connect(conn)
                accepted = True
                if scenario == "late":
                    await conn.receive()
            except provider.ProviderAccountError as error:
                observed = time.perf_counter()
                assert error.raw_error == {"code": "Arrearage"}
                assert "private-fixture" not in str(error)
            finally:
                await asyncio.gather(conn.close(), warm.close())
            assert accepted == (scenario in ("ok", "late"))
            assert (observed is None) == (scenario == "ok")
            elapsed = round(1000 * (observed - sent), 3) if observed is not None else None
            assert elapsed is None or 0 <= elapsed < 1000
            assert conn.ws is warm.ws is None
    assert len(connections) == 1
    assert updates == ([] if scenario == "before" else ["session.update"])
    return dict(case=scenario, borrowed=borrowed, accepted=accepted, dials=len(connections),
                updates=len(updates), denial_ms=elapsed)


async def run():
    order = [(name, borrowed) for name in ("before", "flat", "nested", "ok", "late")
             for borrowed in (False, True)]
    return [await asyncio.wait_for(attempt(*case), 4) for case in order + order[::-1]]


def verify():
    return dict(versions=[platform.python_version(), websockets.__version__], trials=asyncio.run(run()))


if __name__ == "__main__":
    print(json.dumps(verify()))
