"""Offline dual-producer WebRTC check. No business services or microphone."""
import argparse
import asyncio
import fractions
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from aiortc import AudioStreamTrack, VideoStreamTrack, RTCPeerConnection, RTCConfiguration
from av import AudioFrame, VideoFrame

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "qwen-realtime-v2"))
from media_session import ServerMediaRoutes, ServerRequest
from render_backend import Delivery, RenderCapabilities, RenderRegistry
from rtc_transport import (TransportPolicy, negotiate_media, release_peer, run_media_loop,
                           selected_video_codec, server_tracks)


# Two diagnostic audio frequencies and two grey levels per role. They are
# measured from the decoded tracks, independently of the notification path.
MARKERS = {
    "studio-amber": ((350, 45), (650, 89)),
    "studio-blue": ((1250, 155), (1650, 207)),
}


def require(ok, what):
    if not ok:
        raise RuntimeError(what)


async def tick(track):
    loop = asyncio.get_running_loop()
    if not hasattr(track, "base"):
        track.base, track.frames = loop.time(), 0
    await asyncio.sleep(max(0, track.base + track.frames / 50 - loop.time()))
    index = track.frames
    track.frames += 1
    return index


class Signal(AudioStreamTrack):
    def __init__(self, producer):
        super().__init__()
        self.producer = producer

    async def recv(self):
        frame_number = await tick(self)
        producer = self.producer
        if producer.left:
            pcm = producer.pcm
            producer.left -= 1
            if producer.left == 0:
                producer.notify({"generation": producer.generation, "event": "end"})
        else:
            pcm = bytes(640)
        frame = AudioFrame(format="s16", layout="mono", samples=320)
        frame.planes[0].update(pcm)
        frame.sample_rate, frame.pts = 16000, 320 * frame_number
        frame.time_base = fractions.Fraction(1, 16000)
        return frame


class Slate(VideoStreamTrack):
    def __init__(self, producer):
        super().__init__()
        self.producer = producer

    async def recv(self):
        frame_number = await tick(self)
        data = np.full((180, 320, 3), self.producer.level, dtype=np.uint8)
        # Small moving stripe, excluded from the luma check.
        data[:8, (frame_number * 5) % 300: (frame_number * 5) % 300 + 20] = 240
        frame = VideoFrame.from_ndarray(data, format="rgb24")
        frame.pts = frame_number
        frame.time_base = fractions.Fraction(1, 50)
        return frame


class Producer:
    chunk = 320
    motion = error = None

    def __init__(self, request, spec):
        self.capabilities, self.notify = spec, request.notify
        self.tracks = SimpleNamespace(audio=Signal(self), video=Slate(self))
        self.stats = {}
        self.generation, self.left, self.level = 0, 0, 0
        self.stopped = self.released = False

    def queue_depth(self):
        return self.left

    def idle(self):
        return not self.left

    def can_request_motion(self):
        return False

    def request_motion(self, name):
        raise NotImplementedError

    def switch_assets(self, assets, avatar):
        return False

    def cancel(self):
        self.left = 0
        self.generation += 1

    def enqueue(self, wave, metadata, *, start, end, generation):
        if generation != self.generation or self.stopped:
            return False
        require(self.idle() and start and end and len(wave) == self.chunk, "invalid diagnostic block")
        self.pcm = wave.astype("<i2").tobytes()
        self.level, self.left = metadata["level"], metadata["repeat"]
        self.notify({"generation": generation, "event": "start"})
        return True

    async def stop(self):
        if self.stopped:
            return True
        self.cancel()
        for track in (self.tracks.video, self.tracks.audio):
            track.stop()
        self.stopped = True
        return True

    def release(self):
        if not self.stopped:
            return False
        self.pcm = None
        self.released = True
        return True


def register():
    registry = RenderRegistry()
    mapping = {}
    for number, role in enumerate(MARKERS):
        backend = f"fixture-{number}"
        spec = RenderCapabilities(backend, Delivery.SERVER, 50, 16000, True, "session", False)

        async def create(req, expected=role, capabilities=spec):
            require(req.avatar == expected, "cross-role render allocation")
            return Producer(req, capabilities)

        registry.register(spec, create)
        mapping[role] = backend
    return ServerMediaRoutes(registry, mapping)


def audio_frequency(frame):
    wave = frame.to_ndarray().reshape(-1)[::len(frame.layout.channels)].astype(float)
    if np.max(np.abs(wave)) < 500:
        return 0
    return int(round(np.argmax(np.abs(np.fft.rfft(wave))) * frame.sample_rate / len(wave)))


def video_level(frame):
    require((frame.width, frame.height) == (320, 180), "unexpected dimensions")
    return int(np.mean(frame.to_ndarray(format="rgb24")[20:]))


class Probe:
    def __init__(self, role, number):
        self.role, self.number = role, number
        self.received, self.events, self.previous = {}, [], {}
        self.media = None
        self.sender, self.receiver = (RTCPeerConnection(RTCConfiguration(iceServers=[]))
                                      for _ in range(2))
        self.closed = False

    def send(self, phase):
        frequency, grey = MARKERS[self.role][phase]
        signal = 9000 * np.sin(2 * np.pi * frequency * np.arange(320) / 16000)
        accepted = self.media.enqueue(signal, {"level": grey, "repeat": 500}, start=True,
                                      end=True, generation=phase)
        require(accepted == (phase == self.media.generation), "generation mismatch")

    async def open(self, host):
        req = ServerRequest(self.role, f"fixture-{self.number}-{self.role}", self.events.append)
        self.media = await host.open(req)
        require(not self.media.release(), "released a live producer")
        self.send(0)

        @self.receiver.on("track")
        def track_arrived(track):
            require(track.kind not in self.received, "duplicate receiver")
            self.received[track.kind] = track

        for kind in ("audio", "video"):
            self.receiver.addTransceiver(kind, direction="recvonly")
        await self.receiver.setLocalDescription(await self.receiver.createOffer())
        await negotiate_media(self.sender, server_tracks(self.media), self.receiver.localDescription.sdp,
                              policy=TransportPolicy(pacing=True, smooth=True))
        for peer in (self.sender, self.receiver):
            hosts = {line.split()[4] for line in peer.localDescription.sdp.splitlines()
                     if line.startswith("a=candidate:")}
            require(hosts == {"127.0.0.1"}, "non-loopback ICE")
        await self.receiver.setRemoteDescription(self.sender.localDescription)
        require(set(self.received) == {"video", "audio"}, "missing decoded track")
        require(selected_video_codec(self.sender.localDescription.sdp).lower() == "h264", "codec")

    def interrupt(self):
        require(self.media.left > 0, "nothing left to interrupt")
        self.media.cancel()
        self.send(0)
        self.send(1)
        require(self.events == [{"generation": n, "event": "start"} for n in (0, 1)],
                "notification crossed a role or generation")

    async def read(self, kind, phase, count, switched):
        column, tolerance, measure = ((0, 55, audio_frequency) if kind == "audio"
                                      else (1, 9, video_level))
        target = MARKERS[self.role][phase][column]
        previous = MARKERS[self.role][0][column]
        matched = 0
        # Permit only this producer's in-flight packets while switching.
        for index in range(count + 24):
            frame = await self.received[kind].recv()
            require(frame.pts > self.previous.get(kind, -1), "non-monotonic timestamps")
            self.previous[kind] = frame.pts
            value = measure(frame)
            if abs(value - target) <= tolerance:
                matched += 1
                if matched == count:
                    return dict(matched=count, buffered=index + 1 - count)
            elif matched or not ((switched and abs(value - previous) <= tolerance) or
                                 (index < 2 and not value)):
                raise RuntimeError(f"unexpected {kind} marker {value} for {self.role}, phase {phase}")
        raise RuntimeError("marker transition exceeded frame budget")

    async def sample(self, phase, count, switched=False):
        return await asyncio.gather(*(self.read(kind, phase, count, switched)
                                      for kind in ("audio", "video")))

    async def close(self):
        if not self.closed:
            self.closed = True
            if self.media is not None:
                require(await self.media.stop() is True, "producer busy")
            await asyncio.gather(self.sender.close(), self.receiver.close())
            release_peer(self.sender)
            if self.media is not None:
                require(self.media.release(), "buffers held")
                generation = self.media.generation
                require(await self.media.stop() and self.media.release() and
                        self.media.generation == generation, "non-idempotent shutdown")
            require(self.sender.connectionState == self.receiver.connectionState == "closed",
                    "peer open")


async def check_round(host, number):
    roles = list(MARKERS)
    if number % 2:
        roles.reverse()
    first, second = (Probe(role, number) for role in roles)
    try:
        await asyncio.gather(first.open(host), second.open(host))
        samples = list(await asyncio.gather(first.sample(0, 16), second.sample(0, 16)))
        first.interrupt()
        samples.extend(await asyncio.gather(first.sample(1, 15, True), second.sample(0, 15)))
        second.interrupt()
        samples.extend(await asyncio.gather(first.sample(1, 15), second.sample(1, 15, True)))
        await first.close()
        samples.append(await second.sample(1, 10))
        return dict(matched_per_track=sum(s[0]["matched"] for s in samples),
                    max_buffered=[max(s[i]["buffered"] for s in samples) for i in range(2)])
    finally:
        await asyncio.gather(first.close(), second.close())


async def run(rounds):
    host = register()
    with patch("aioice.ice.get_host_addresses", return_value=["127.0.0.1"]):
        result = [await asyncio.wait_for(check_round(host, n), timeout=20) for n in range(rounds)]
    require(not any(m in sys.modules for m in ("livetalking_media", "gateway50", "rtc_manager")),
            "unexpected host import")
    return dict(rounds=rounds, sessions=rounds * 2, markers_per_track=sum(
        row["matched_per_track"] for row in result), max_buffered=[
            max(row["max_buffered"][i] for row in result) for i in range(2)])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=2, choices=range(1, 21))
    print(json.dumps(run_media_loop(run(parser.parse_args().rounds))))
