"""Offline round-trip check and matched full-frame x264 re-encode. No external I/O."""
import hashlib
import json
import struct
from fractions import Fraction

import av
import numpy as np

from edge_format import FPS, index
from local_player import DATA, SITE


def samples(q, version):
    with (SITE/f'turn{q}.bin').open('rb') as f:
        def record():
            n, = struct.unpack('<I', f.read(4))
            return f.read(n)
        header = json.loads(record())
        assert header['version'] == version and header['side'] == 208
        decoder = av.CodecContext.create('h264','r')
        decoder.thread_count = 1
        for n in range(header['frames']):
            raw = record()
            seq, pose, x, y, _ = struct.unpack_from('<IHHHB', raw)
            assert seq == n and pose == index(n+header['phase'])
            frame, = decoder.decode(av.Packet(raw[651:]))
            assert frame.width == frame.height == 208
            yield pose,x,y,raw[11:651],frame.to_ndarray(format='bgr24'),len(raw)-651
        assert not f.read(1)


def compare():
    meta = json.loads((DATA/'meta.json').read_text())
    with av.open(str(DATA/'base.mkv')) as f:
        frames = [v.to_ndarray(format='bgr24') for v in f.decode(video=0)]
    assert [hashlib.sha256(a).hexdigest() for a in frames] == meta['hashes']
    result = []
    with av.open(str(DATA/'xiaolin-preview.mp4'), 'w', options={'movflags':'+faststart'}) as out:
        v = out.add_stream('libx264',rate=FPS)
        v.width,v.height,v.pix_fmt = 1080,1920,'yuv420p'
        v.options = {'preset':'veryfast','tune':'zerolatency','profile':'baseline','crf':'14',
                     'x264-params':'keyint=25:min-keyint=25:scenecut=0:repeat-headers=1:threads=4'}
        a = out.add_stream('aac',rate=16000)
        a.layout = 'mono'
        a.bit_rate = 64000
        seq = 0
        for q in (1,12,21):
            roi_bytes = full_bytes = n = 0
            for pose,x,y,pcm,roi,size in samples(q,meta['version']):
                image = frames[pose].copy()
                image[y:y+208,x:x+208] = roi
                vid = av.VideoFrame.from_ndarray(image,format='bgr24')
                vid.pts,vid.time_base = seq,Fraction(1,FPS)
                ps = v.encode(vid)
                full_bytes += sum(p.size for p in ps)
                out.mux(ps)
                af = av.AudioFrame.from_ndarray(np.frombuffer(pcm,'<i2').reshape(1,-1),format='s16',layout='mono')
                af.sample_rate,af.pts,af.time_base = 16000,seq*320,Fraction(1,16000)
                out.mux(a.encode(af))
                seq += 1
                n += 1
                roi_bytes += size
            result.append(dict(q=q,n=n,roi=roi_bytes,full=full_bytes,pcm=n*640,wire=n*651+roi_bytes))
        assert not v.encode(None)
        out.mux(a.encode(None))
    with av.open(str(DATA/'xiaolin-preview.mp4')) as check:
        assert sum(1 for f in check.decode(video=0)) == seq
    with av.open(str(DATA/'xiaolin-preview.mp4')) as check:
        samples_out = sum(f.samples for f in check.decode(audio=0))
        assert abs(samples_out-320*seq)<1024
    print(result)
    (DATA/'matched.json').write_text(json.dumps(result,indent=2))


if __name__ == '__main__':
    compare()
