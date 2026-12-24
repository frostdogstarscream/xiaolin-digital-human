"""Deterministic Main 4.2 decoding load. No avatar frames or microphone input."""
import base64
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import re
import sys


def pattern():
    import av
    import numpy as np
    ctx=av.CodecContext.create('libx264', 'w')
    ctx.width, ctx.height = 1080, 1920
    ctx.pix_fmt='yuv420p'
    ctx.bit_rate=6_800_000
    ctx.time_base=Fraction(1, 50)
    ctx.framerate=Fraction(50, 1)
    ctx.options={'profile':'main','level':'4.2','tune':'zerolatency','bf':'0','preset':'veryfast',
                 'x264-params':'cabac=1:8x8dct=0:keyint=100:scenecut=0:force-cfr=1:'
                               'vbv-maxrate=6800:vbv-bufsize=1360:nal-hrd=cbr'}
    ctx.open()
    if ctx.options:
        raise RuntimeError('Unapplied fixture options')
    y,x=np.ogrid[:1920,:1080]
    field=((x//9 ^ y//13)*7 + y//4 + x//6) % 205 + 25
    yuv=np.full((2880,1080),128,dtype=np.uint8)
    values=[]
    parameters=set()
    for i in range(250):
        yuv[:1920] = np.roll(field, (i*2,i*4), axis=(0,1))
        yuv[200+i*3:584+i*3,60+i*2:444+i*2] //= 2
        yuv[1920:2400] = 90+(i%90)
        yuv[2400:] = 175-(i%90)
        frame=av.VideoFrame.from_ndarray(yuv,format='yuv420p')
        frame.pts,frame.time_base=i,ctx.time_base
        packets=ctx.encode(frame)
        if len(packets)!=1 or packets[0].pts!=i:
            raise ValueError('Unexpected picture delay')
        data=bytes(packets[0])
        nalus=re.split(b'\x00\x00\x00?\x01',data)
        sps=[nal[1:4].hex() for nal in nalus if nal and nal[0]&31==7]
        if packets[0].is_keyframe != (i%100==0) or bool(sps)!=packets[0].is_keyframe:
            raise ValueError('Unexpected IDR cadence')
        parameters.update(sps)
        values.append({'key':packets[0].is_keyframe,'chunk':base64.b64encode(data).decode('ascii')})
    if ctx.encode(None) or len(parameters)!=1:
        raise ValueError('Unexpected profile change or delayed data')
    profile=parameters.pop()
    if not re.fullmatch(r'4d[0-9a-f]{2}2a',profile):
        raise ValueError('Expected Main level 4.2')
    return dict(width=1080,height=1920,fps=50,codec='avc1.'+profile,frames=values)


def main(target):
    fixture=pattern()
    data=json.dumps(fixture,separators=(',',':')).encode()
    with Path(target).open('xb') as f:
        f.write(data)
    print(fixture['codec'],len(fixture['frames']),len(data),hashlib.sha256(data).hexdigest())


if __name__=='__main__':
    main(sys.argv[1])
