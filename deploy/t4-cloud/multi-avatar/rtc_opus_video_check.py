"""Compare decoded pixels and packetized libx264 output on the B4.17 test card."""

import av, aiortc
from aiortc.codecs.h264 import H264Encoder, H264Decoder, h264_depayload
from aiortc.jitterbuffer import JitterFrame
from pathlib import Path
import hashlib, base64, json, sys
from fractions import Fraction


def probe(p, install_guard=False):
    assert (
        hashlib.sha256(p.read_bytes()).hexdigest()
        == "349d492ce42352e408cf1038d64a1646c8c6b0ad07fde6d8118eba18199ebd4d"
    )
    if install_guard:
        from rtc_opus_compat import install

        assert install(av, aiortc, validation=True)
    data = json.loads(p.read_bytes())
    base = Fraction(1, 50)
    dec = H264Decoder()
    dec2 = H264Decoder()
    enc = H264Encoder()
    decsum, encsum, recsum = [hashlib.sha256() for _ in range(3)]
    count = encoded = red = volume = 0
    last = -1800
    for i, row in enumerate(data["frames"]):
        compressed = base64.b64decode(row["chunk"], validate=True)
        for frame in dec.decode(JitterFrame(compressed, i * 1800)):
            assert (frame.width, frame.height, frame.pts) == (1080, 1920, count * 1800)
            decsum.update(frame.to_ndarray(format="yuv420p").tobytes())
            count += 1
            if i >= 50:
                continue
            frame.pts = i
            frame.time_base = base
            payloads, ts = enc.encode(frame, force_keyframe=(i == 25))
            if payloads:
                assert ts == last + 1800
                last = ts
                encoded += 1
                data2 = b"".join(h264_depayload(b) for b in payloads)
                encsum.update(data2)
                volume += len(data2)
                for frame2 in dec2.decode(JitterFrame(data2, ts)):
                    assert (frame2.width, frame2.height, frame2.pts) == (
                        1080,
                        1920,
                        red * 1800,
                    )
                    recsum.update(frame2.to_ndarray(format="yuv420p").tobytes())
                    red += 1
    return dict(
        av=av.__version__,
        aiortc=aiortc.__version__,
        patch=install_guard,
        frames=count,
        encoded=encoded,
        decoded=red,
        volume=volume,
        pixels=decsum.hexdigest(),
        packets=encsum.hexdigest(),
        red_pixels=recsum.hexdigest(),
    )


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Runtime assertions required")
    if sys.argv[2:] not in (["guard"], ["original"]):
        raise SystemExit("Expected original or guard")
    print(json.dumps(probe(Path(sys.argv[1]), sys.argv[2] == "guard")))
