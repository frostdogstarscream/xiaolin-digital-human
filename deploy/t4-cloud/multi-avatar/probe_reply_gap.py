"""Run only in a fresh diagnostic interpreter, never inside a serving event loop.
Uses a temporary state directory, a loopback WebSocket and an independent RTC peer.
No live settings, business prompts, tools, user speech or session takeover.
"""
import argparse
import asyncio
import audioop
import base64
import json
import os
import socket
import struct
import tempfile
import time
from pathlib import Path

clock = time.monotonic
STOP = "input_audio_buffer.speech_stopped"
CREATE = "response.created"


def ms(start, end):
    return round(1000 * (end - start), 3)


def retransmits(ws):
    sock = ws.transport.get_extra_info("socket")
    raw = sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_INFO, 104)
    return struct.unpack_from("=I", raw, 100)[0]


class Measurement:
    def __init__(self):
        self.row = {}
        self.frames = {}
        self.current = False
        self.lags = []
        self.tasks = []

    def begin(self, turn):
        self.stop = self.created = None
        self.row = dict(turn=turn, notify_ms=0, nod_ms=0, motion_ms=0,
                        requested=0, ping_ms=None, ping_count=0)
        self.frames = {}
        self.lags = []
        self.current = True

    async def monitor(self):
        while True:
            t = clock()
            await asyncio.sleep(.005)
            if self.current:
                self.lags.append((t, clock()))

    async def delayed_ping(self, ws, row):
        # Do not change the common case. Probe the same socket only during a stall.
        await asyncio.sleep(.100)
        while self.row is row and CREATE not in self.frames and self.current:
            try:
                pong = await ws.ping()
                delay = await asyncio.wait_for(pong, 1.2)
                row["ping_count"] += 1
                row["ping_ms"] = max(row["ping_ms"] or 0, round(delay * 1000, 3))
            except Exception:
                row["ping_error"] = True
                break
            await asyncio.sleep(.25)

    def observe(self, ws, raw, now):
        if not self.current or not isinstance(raw, str):
            return
        if STOP not in raw and CREATE not in raw:
            return
        kind = json.loads(raw)["type"]
        if kind not in (STOP, CREATE) or kind in self.frames:
            return
        self.frames[kind] = now
        if kind == STOP:
            self.tcp0 = retransmits(ws)
            self.tasks.append(asyncio.create_task(self.delayed_ping(ws, self.row)))
        elif STOP in self.frames:
            self.row["tcp_retx"] = retransmits(ws) - self.tcp0

    def track_frames(self):
        # websockets 12 transfer_data reads a complete message before queueing it.
        from websockets.legacy.protocol import WebSocketCommonProtocol
        read = WebSocketCommonProtocol.read_message

        async def framed(ws):
            raw = await read(ws)
            self.observe(ws, raw, clock())
            return raw

        WebSocketCommonProtocol.read_message = framed

    def install(self, gw, session):
        self.track_frames()
        receive = gw.QwenConnection.receive
        emit = session.emit
        nod = session._maybe_listen_nod
        motion = session.p.request_motion

        async def delivered(conn):
            event = await receive(conn)
            now = clock()
            if self.current:
                if event["type"] == STOP:
                    self.stop = now
                elif event["type"] == CREATE:
                    self.created = now
            return event

        async def notify(kind, **data):
            t = clock()
            await emit(kind, **data)
            if self.current and kind == "speech_stopped":
                self.row["notify_ms"] = ms(t, clock())

        async def listen():
            t = clock()
            await nod()
            self.row["nod_ms"] = ms(t, clock())

        def request(action):
            t = clock()
            value = motion(action)
            if self.current and action == "acknowledge-nod":
                self.row.update(requested=1, motion_ms=ms(t, clock()))
            return value

        gw.QwenConnection.receive = delivered
        session.emit = notify
        session._maybe_listen_nod = listen
        session.p.request_motion = request

    def finish(self, timing):
        self.current = False
        a, b = self.frames[STOP], self.frames[CREATE]
        assert a <= self.stop <= self.created and b <= self.created
        lag = max([0] + [ms(t, u) - 5 for t, u in self.lags
                         if u >= a and t <= self.created])
        self.row.update(frame_gap_ms=ms(a, b), gateway_gap_ms=ms(self.stop, self.created),
                        stop_queue_ms=ms(a, self.stop), created_queue_ms=ms(b, self.created),
                        loop_lag_ms=round(lag, 3), first_pcm_ms=timing["stop_to_pcm_ms"],
                        original_ms=timing["stop_to_created_ms"])
        print("TRACE", json.dumps(self.row, separators=(",", ":")), flush=True)


async def question(gw):
    conn = gw.QwenConnection(voice=gw.voice_for("xiaolin"),
                             instructions="只朗读指定的一句问句，不要解答。", tools=[])
    data = bytearray()
    try:
        await conn.connect()
        await conn.send("conversation.item.create", item=dict(type="message", role="user",
                        content=[dict(type="input_text", text="请朗读这句话：一加一等于几？只回答数字。")]))
        await conn.send("response.create")
        while True:
            event = await asyncio.wait_for(conn.receive(), 12)
            if event["type"] == "response.audio.delta":
                data.extend(base64.b64decode(event["delta"]))
            if event["type"] == "response.done":
                break
        assert data
        return audioop.ratecv(data, 2, 1, 24000, 16000, None)[0]
    finally:
        await conn.close()


async def run(folder, groups=4):
    import aiohttp
    from aiohttp.test_utils import TestServer
    from aiortc import RTCPeerConnection, RTCConfiguration, RTCSessionDescription
    import gateway50 as gw

    assert gw.AVATARS == ("xiaolin",)
    gw.OUT = folder
    gateway = gw.Gateway()
    assert gateway.settings.directory.resolve() == folder.resolve()
    assert gateway.settings.value["model"] == "qwen-audio-3.1-realtime-flash"
    assert gateway.settings.value["vad_silence_ms"] == 600
    assert gateway.settings.enabled("gestures")
    assert gateway.settings.value["dialogue_mode"] == "qwen_realtime"
    assert gateway.settings.value["lipsync_backend"] == "wav2lip"

    async def skip(*args, **kwargs):
        return None

    gateway._warm_welcome_cache = gateway._fetch_xuzhou_weather = gateway.refresh_fay_state = skip
    await gateway.startup(None)
    pcm = await question(gw)
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    tasks = []
    frames = []

    @pc.on("track")
    def got_track(track):
        async def consume():
            while True:
                await track.recv()
                if track.kind == "video":
                    frames.append(clock())
        tasks.append(asyncio.create_task(consume()))

    # Local sink for the real aiohttp notifications. No incoming commands accepted.
    ready = asyncio.Future()

    async def sink(request):
        ws = gw.web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        ready.set_result(ws)
        async for _ in ws:
            pass
        return ws

    app = gw.web.Application()
    route = "/" + os.urandom(16).hex()
    app.router.add_get(route, sink)
    trace = Measurement()
    async with TestServer(app, host="127.0.0.1") as server, aiohttp.ClientSession() as http:
        async with http.ws_connect(server.make_url(route)) as client:
            session = gw.Session(gateway, await ready, "synthetic")
            session.validation = True
            gateway.owner = session
            pc.addTransceiver("audio", direction="recvonly")
            pc.addTransceiver("video", direction="recvonly")
            await pc.setLocalDescription(await pc.createOffer())
            answer = await session.offer({"sdp": pc.localDescription.sdp})
            assert session.video_codec == "H264"
            await pc.setRemoteDescription(RTCSessionDescription(**answer))
            while len(frames) < 100:
                await asyncio.sleep(.1)
            trace.install(gw, session)
            tasks.append(asyncio.create_task(trace.monitor()))
            events = asyncio.Queue()
            stopped = asyncio.Event()

            async def read_events():
                async for message in client:
                    e = message.json()
                    if e["type"] == "speech_stopped":
                        stopped.set()
                    await events.put(e)
            tasks.append(asyncio.create_task(read_events()))

            async def until(kind):
                async with asyncio.timeout(22):
                    while True:
                        e = await events.get()
                        assert e["type"] != "error"
                        if e["type"] == kind:
                            return e

            try:
                print("START", session.video_codec, groups, flush=True)
                for batch in range(groups):
                    await session.text("请只说一个字，好。")
                    await until("playback_done")
                    for i in range(6):
                        await asyncio.sleep(1)
                        trace.begin(batch * 6 + i + 1)
                        stopped.clear()
                        start = clock()
                        data = pcm + bytes(32000 * 2)
                        for off in range(0, len(data), 1280):
                            await asyncio.sleep(max(0, start + (off+1280)/32000 - clock()))
                            await session.audio(data[off:off+1280].ljust(1280, b"\0"))
                            if stopped.is_set():
                                break
                        playing = await until("playing")
                        timing = playing["timing"]
                        assert timing["validation"] and not timing["tool_used"]
                        assert timing["source"] == "voice" and timing["vad_ms"] == 600
                        await until("playback_done")
                        trace.finish(timing)
                        await asyncio.sleep(.25)
                    await session.stop_provider()
                print("DONE", len(frames), round((len(frames)-1)/(frames[-1]-frames[0]), 2), flush=True)
            finally:
                for task in tasks + trace.tasks:
                    task.cancel()
                await asyncio.gather(*tasks, *trace.tasks, return_exceptions=True)
                await gateway.shutdown(None)
                await pc.close()


async def direct(groups):
    """Use only the provider adapter, without a gateway, renderer or RTC."""
    import provider
    trace = Measurement()
    pcm = await question(provider)
    trace.track_frames()
    monitor = asyncio.create_task(trace.monitor())

    async def feed(conn):
        data = pcm + bytes(32000 * 2)
        start = clock()
        for off in range(0, len(data), 1280):
            await asyncio.sleep(max(0, start + (off+1280)/32000 - clock()))
            audio = base64.b64encode(data[off:off+1280]).decode()
            await conn.send("input_audio_buffer.append", audio=audio)
            if STOP in trace.frames:
                break

    try:
        for batch in range(groups):
            conn = provider.QwenConnection(voice=provider.voice_for("xiaolin"),
                      instructions="你是合成语音测试助手，请仅用简短中文回答。", tools=[],
                      vad_threshold=.65, vad_silence_ms=600)
            try:
                await conn.connect()
                await conn.send("conversation.item.create", item=dict(type="message", role="user",
                                content=[dict(type="input_text", text="请只说一个字，好。")]))
                await conn.send("response.create")
                while (await asyncio.wait_for(conn.receive(), 12))["type"] != "response.done":
                    pass
                await conn.send("input_audio_buffer.clear")
                for turn in range(6):
                    await asyncio.sleep(1)
                    trace.begin(batch*6 + turn + 1)
                    first = None
                    async with asyncio.TaskGroup() as group:
                        group.create_task(feed(conn))
                        while True:
                            event = await asyncio.wait_for(conn.receive(), 12)
                            kind = event["type"]
                            if kind == STOP:
                                trace.stop = clock()
                            elif kind == CREATE:
                                trace.created = clock()
                                await conn.send("input_audio_buffer.clear")
                            elif kind == "response.audio.delta" and first is None:
                                first = clock()
                            elif kind == "response.done":
                                break
                    assert first is not None
                    trace.finish(dict(stop_to_pcm_ms=round(ms(trace.stop, first)),
                                      stop_to_created_ms=round(ms(trace.stop, trace.created))))
                    if trace.row["frame_gap_ms"] >= 1500:
                        return
            finally:
                await conn.close()
    finally:
        for task in [monitor, *trace.tasks]:
            task.cancel()
        await asyncio.gather(monitor, *trace.tasks, return_exceptions=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["direct", "rtc"])
    parser.add_argument("--groups", type=int, choices=range(1, 6), default=1)
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    with tempfile.TemporaryDirectory(prefix="xl-voice-check-") as tmp:
        os.environ["QWEN_STATE_DIR"] = tmp
        job = direct(args.groups) if args.mode == "direct" else run(Path(tmp), args.groups)
        asyncio.run(asyncio.wait_for(job, 235))
