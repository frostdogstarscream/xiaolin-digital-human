"""Build a short, lossless, frame-indexed local base clip from the existing cache."""
import hashlib
import json
from pathlib import Path

COUNT = 100
FPS = 50
SAMPLES = 320
ROOT = Path('/edge')


def index(phase):
    k = phase % (2 * COUNT - 2)
    return min(k, 2 * COUNT - 2 - k)


def build():
    import av
    import numpy as np
    cache = Path('/formal/material-cache/idle')
    frames = np.load(cache/'frames.npy', mmap_mode='r')
    coords = json.loads((cache/'coords.json').read_text())[:COUNT]
    assert frames.shape[1:] == (1920, 1080, 3) and len(coords) == COUNT
    hashes = []
    out = ROOT/'base.mkv'
    with av.open(str(out), 'w') as f:
        s = f.add_stream('libx264rgb', rate=FPS)
        s.width, s.height, s.pix_fmt = 1080, 1920, 'bgr24'
        s.options = dict(crf='0', preset='veryfast', threads='4')
        for bgr in frames[:COUNT]:
            hashes.append(hashlib.sha256(bgr).hexdigest())
            f.mux(s.encode(av.VideoFrame.from_ndarray(bgr, format='bgr24')))
        f.mux(s.encode())
    version = hashlib.sha256(json.dumps([hashes, coords]).encode()).hexdigest()
    meta = dict(version=version, avatar='xiaolin', clip='idle', fps=FPS, count=COUNT,
                hashes=hashes, coords=coords, sha256=hashlib.sha256(out.read_bytes()).hexdigest())
    (ROOT/'meta.json').write_text(json.dumps(meta))
    print('base', version[:12], frames.shape, out.stat().st_size, flush=True)


if __name__ == '__main__':
    build()
