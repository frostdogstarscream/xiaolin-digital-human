"""Offline synthetic standby retirement with loopback H264 and Opus, no external ICE."""
import asyncio
import json
import platform
import queue
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import aioice.ice
import aiortc
from aiortc import AudioStreamTrack, RTCConfiguration, RTCPeerConnection, VideoStreamTrack

from rtc_transport import negotiate_media, selected_video_codec
from session_lifecycle import SessionLifetime, STANDBY_RELEASED


CASES = ("stable", "double", "same_role", "revision", "speaking", "late_control", "late_owner", "refused")


class Owner:
    pass


def tracks():
    pair = NS(audio=AudioStreamTrack(), video=VideoStreamTrack())
    # Real tracks provide silent audio and blank frames. These sentinel queues
    # independently check which adapter the retiring session drained.
    for track in (pair.audio, pair.video):
        track._queue = queue.SimpleQueue()
        track._queue.put(1)
    return pair


def clear(pending):
    while not pending.empty():
        pending.get_nowait()


async def exercise(case):
    if case not in CASES:
        raise ValueError("Unknown fixture")
    config = RTCConfiguration(iceServers=[])
    client, server = RTCPeerConnection(config), RTCPeerConnection(config)
    owner = Owner()
    owner.pc, owner.created_at = server, time.monotonic()
    original, replacement = tracks(), tracks()
    owner.player = original
    owner.p = NS(release_session_buffers=Mock())
    owner.release_render = Mock()
    owner.awake = owner.closed = owner.user_speaking = owner.playback_active = owner.fay_active = False
    owner.reader = owner.provider = None
    owner.wake_listening = True
    owner.background = set()
    owner.idle = asyncio.Event()
    owner.idle.set()
    owner.ws = socket = NS(closed=False, close=AsyncMock())
    other = NS(closed=False, close=AsyncMock())
    state = dict(avatar_id="mock-amber", revision=11)
    owner.gateway = NS(owner=owner, settings=NS(value=state),
                       transport=NS(standby_release=True, verified_release=True))

    async def proof():
        await asyncio.sleep(0)
        if case == "same_role":
            owner.ws = other
        if case == "revision":
            state["revision"] += 1
        if case == "speaking":
            owner.user_speaking = True
        return case != "refused"

    async def stop():
        if case == "late_control":
            owner.ws, owner.player = other, replacement
        if case == "late_owner":
            owner.gateway.owner = object()

    owner.stop_listening = stop
    owner.path_proof = NS(retired=proof)
    lifetime = SessionLifetime(owner)
    try:
        for kind in ("audio", "video"):
            client.addTransceiver(kind, direction="recvonly")
        await client.setLocalDescription(await client.createOffer())
        await negotiate_media(server, original, client.localDescription.sdp)
        answer = server.localDescription
        if selected_video_codec(answer.sdp) != "H264" or "opus/48000" not in answer.sdp.lower():
            raise ValueError("Synthetic codec negotiation failed")
        await client.setRemoteDescription(answer)
        channels = [r.track for r in client.getReceivers()]
        if sorted(c.kind for c in channels) != ["audio", "video"]:
            raise ValueError("Need two received tracks")
        for _ in range(2):
            await asyncio.gather(*(c.recv() for c in channels))
        attempts = 12 if case == "double" else 1
        outcomes = await asyncio.gather(*(lifetime.release_standby(clear) for _ in range(attempts)))
        selected = sum(outcomes)
        accepted = case in ("stable", "double", "late_control", "late_owner")
        if selected != int(accepted):
            raise ValueError("Unexpected number of ownership grants")
        continued = False
        if not accepted:
            socket.close.assert_not_awaited()
            if server.connectionState != "connected" or owner.closed:
                raise ValueError("Healthy peer closed before authorization")
            await asyncio.gather(*(c.recv() for c in channels))
            continued = True
            # Restore the fixture to close the original socket normally.
            owner.ws = socket
            await lifetime.close(1000, clear)
        expected = STANDBY_RELEASED if case in ("stable", "double") else 1000
        socket.close.assert_awaited_once_with(code=expected)
        other.close.assert_not_called()
        owner.p.release_session_buffers.assert_called_once()
        owner.release_render.assert_called_once()
        if (server.connectionState != "closed" or lifetime.counts["closed"] != 1
                or lifetime.late or lifetime.retiring or not lifetime.media_released):
            raise ValueError("Unfinished owner cleanup")
        levels = [c._queue.qsize() for c in (original.audio, original.video, replacement.audio, replacement.video)]
        if levels != [0, 0, 1, 1]:
            raise ValueError("Unexpected adapter buffers")
        return dict(case=case, requests=attempts, accepted=selected, continued=continued,
                    close_code=socket.close.await_args.kwargs["code"], replacement_closes=other.close.await_count,
                    media_released=lifetime.media_released, late_changes=lifetime.counts["standby_binding_changed"])
    finally:
        await server.close()
        await client.close()
        for track in (replacement.audio, replacement.video):
            track.stop()


def verify():
    rows = []
    with patch.object(aioice.ice, "get_host_addresses", return_value=["127.0.0.1"]):
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            for order in (CASES, reversed(CASES)):
                for case in order:
                    rows.append(runner.run(asyncio.wait_for(exercise(case), 10)))
    return dict(versions=[platform.python_version(), aiortc.__version__], trials=rows)


if __name__ == "__main__":
    print(json.dumps(verify()))
