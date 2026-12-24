"""Offline clock / track probe. No STUN, microphone, provider or avatar data."""
import asyncio
import fractions
import json
import time
from types import SimpleNamespace
from unittest.mock import patch

from aiortc import (AudioStreamTrack, VideoStreamTrack, RTCConfiguration,
                    RTCPeerConnection)
from av import VideoFrame
from render_backend import Delivery, RenderCapabilities
from rtc_transport import (TransportPolicy, negotiate_media, selected_video_codec,
                           server_tracks, release_peer)


class ClockTrack(VideoStreamTrack):
    def __init__(self, rate):
        super().__init__()
        self.rate = rate
        self.start = None
        self.number = 0

    async def recv(self):
        if self.readyState != "live":
            from aiortc.mediastreams import MediaStreamError
            raise MediaStreamError
        if self.start is None:
            self.start = time.monotonic()
        await asyncio.sleep(max(0, self.start + self.number / self.rate - time.monotonic()))
        # Test cards contain no face data. Keep the encoder cost small.
        frame = VideoFrame(160, 96, "yuv420p")
        for i, plane in enumerate(frame.planes):
            value = 128 if i else 16 + (self.number % 210)
            plane.update(bytes([value]) * plane.buffer_size)
        frame.pts = self.number * 90000 // self.rate
        frame.time_base = fractions.Fraction(1, 90000)
        self.number += 1
        return frame


async def measure(rate, seconds=2):
    config = RTCConfiguration(iceServers=[])
    sender, receiver = RTCPeerConnection(config), RTCPeerConnection(config)
    spec = RenderCapabilities("clock-card", Delivery.SERVER, rate, 16000, False, "session", False)
    media = SimpleNamespace(capabilities=spec, tracks=SimpleNamespace(
        audio=AudioStreamTrack(), video=ClockTrack(rate)))
    received = {}
    @receiver.on("track")
    def on_track(track):
        received[track.kind] = track

    async def read(kind, count):
        records = []
        for _ in range(count):
            frame = await received[kind].recv()
            records.append((time.monotonic(), float(frame.pts * frame.time_base)))
        return records

    with patch("aioice.ice.get_host_addresses", return_value=["127.0.0.1"]):
        try:
            for kind in ("audio", "video"):
                receiver.addTransceiver(kind, direction="recvonly")
            await receiver.setLocalDescription(await receiver.createOffer())
            await negotiate_media(sender, server_tracks(media), receiver.localDescription.sdp,
                                  policy=TransportPolicy(pacing=True, smooth=True))
            for pc in (sender, receiver):
                hosts = {line.split()[4] for line in pc.localDescription.sdp.splitlines()
                         if line.startswith("a=candidate:")}
                if hosts != {"127.0.0.1"}:
                    raise RuntimeError("Unexpected network interface")
            await receiver.setRemoteDescription(sender.localDescription)
            audio, video = await asyncio.wait_for(asyncio.gather(
                read("audio", seconds * 50 + 1), read("video", seconds * rate + 1)), seconds + 8)
            # Discard the jitter-buffer startup before measuring wall cadence.
            result = dict(rate=rate, codec=selected_video_codec(sender.localDescription.sdp),
                          received=len(video), audio=len(audio),
                          wall_fps=round((len(video)-6) / (video[-1][0]-video[5][0]), 3),
                          audio_s=round(audio[-1][1]-audio[0][1], 5),
                          video_s=round(video[-1][1]-video[0][1], 5),
                          max_pts_error_ms=round(max(abs(b[1]-a[1]-1/rate)
                                                    for a, b in zip(video, video[1:]))*1000, 4),
                          pacing=bool(getattr(sender, "video_pacer", None)))
        finally:
            await asyncio.gather(sender.close(), receiver.close())
            release_peer(sender)
            for track in (media.tracks.audio, media.tracks.video):
                track.stop()
    result.update(closed=sender.connectionState == receiver.connectionState == "closed",
                  detached=not getattr(sender, "video_pacer", None))
    return result


async def main():
    for rate in (25, 50):
        result = await measure(rate)
        print(json.dumps(result))
        assert result["pacing"] and result["closed"] and result["detached"]
        assert result["codec"].lower() == "h264"
        assert result["max_pts_error_ms"] < 0.1
        assert result["video_s"] == result["audio_s"] == 2.0


if __name__ == "__main__":
    asyncio.run(main())
