"""Isolated Xiaolin test sender. Loopback only. No production session, memory or tools."""
import asyncio
import audioop
import base64
import hashlib
import json
import struct
import sys
import time
import wave
from fractions import Fraction
from pathlib import Path

import av
import cv2
import numpy as np
from aiohttp import web
from edge_format import COUNT, FPS, ROOT, SAMPLES, index

APP = Path('/formal/avatar-2d')
sys.path[:0] = [str(APP/'experiments'/d) for d in ('presenter-50fps','qwen-realtime-v2')]
import engine50
from seeduplex import SeedConnection, read_event

META = json.loads((ROOT/'meta.json').read_text())
SIDE = 208
ORIGIN = 'http://127.0.0.1:18780'
HEADER = struct.Struct('<IHHHB')
lock = asyncio.Lock()


def fixture(i):
    with wave.open(str(APP/f'clips/q{i}.wav')) as f:
        assert (f.getframerate(), f.getnchannels(), f.getsampwidth()) == (16000,1,2)
        return f.readframes(f.getnframes())


def load_model():
    assets = engine50.Assets()
    p = engine50.Presenter(engine50.options('edge-lab'), assets, lambda _: None)
    assert p.batch_size == 4 and assets.device == 'cuda'
    for i, expected in enumerate(META['hashes']):
        if hashlib.sha256(assets.frame('idle', i)).hexdigest() != expected:
            raise ValueError('different base')
    assert assets.clips['idle'][1][:COUNT] == META['coords']
    p._infer([('idle',0)]*4, np.zeros(44*SAMPLES,np.float32))
    return p


def encoder():
    c = av.CodecContext.create('libx264','w')
    c.width = c.height = SIDE
    c.pix_fmt = 'yuv420p'
    c.time_base = Fraction(1,FPS)
    c.framerate = Fraction(FPS,1)
    c.options = {'preset':'veryfast','tune':'zerolatency','profile':'baseline','crf':'14',
                 'x264-params':'keyint=25:min-keyint=25:scenecut=0:repeat-headers=1:threads=1'}
    c.open()
    return c


def region(p, token, pred, strength):
    # Same native-pixel alpha blend as engine50._compose, restricted to the face.
    name, i = token
    frame = p.assets.frame(name, i)
    x,y,x2,y2 = engine50.get_student_box256(p.assets.clips[name][1][i], frame.shape)
    w,h = x2-x,y2-y
    alpha = cv2.resize(p.assets.compose_alpha_256,(w,h),interpolation=cv2.INTER_LINEAR)
    alpha = alpha.reshape(h,w,1)*strength
    left, top = (x+x2-SIDE)//2, y2-SIDE
    assert w <= SIDE and left >= 0 and top >= 0 and h >= SIDE
    assert not np.any(alpha[:h-SIDE])
    roi = frame[top:y2,left:left+SIDE].copy()
    patch = cv2.resize(pred,(w,h),interpolation=cv2.INTER_LINEAR)[-SIDE:]
    a = alpha[-SIDE:]
    old = roi[:,x-left:x2-left]
    old[:] = (patch*a+old*(1.0-a)).astype(np.uint8)
    return left,top,roi


def batch(p, codec, phase, offset, window, tail):
    tokens = [('idle',index(phase+offset+i)) for i in range(4)]
    pred = p._infer(tokens,window)
    packets = []
    for j, tok in enumerate(tokens):
        seq = offset+j
        alpha = 1.
        if tail is not None and seq >= tail+22:
            t = max(0., (tail+30-seq)/9.)
            alpha = t*t*(3-2*t)
        x,y,roi = region(p,tok,pred[j],alpha)
        if seq < 4:
            ref = p._compose(tok,pred[j],alpha)
            if not np.array_equal(roi,ref[y:y+SIDE,x:x+SIDE]):
                raise ValueError('reference mismatch')
        image = av.VideoFrame.from_ndarray(roi,format='bgr24')
        image.pts = seq
        au, = codec.encode(image)
        packets.append(HEADER.pack(seq,tok[1],x,y,au.is_keyframe)+bytes(au))
    return packets


async def model_audio(q, queue):
    conn = SeedConnection(instructions='你是小霖。请用一句话直接回答，控制在二十个字以内。',tools=[])
    try:
        await conn.connect()
        async def send():
            loop = asyncio.get_running_loop()
            start = loop.time()
            pcm = fixture(q)
            for i in range(0,len(pcm),640):
                await asyncio.sleep(max(0,start+(i+640)/32000-loop.time()))
                conn.append_pcm(pcm[i:i+640])
        feeder = asyncio.create_task(send())
        state = None
        try:
            while True:
                e = await read_event(conn.ws)
                kind = e['type']
                if kind == 'response.output_audio.delta':
                    pcm,state = audioop.ratecv(base64.b64decode(e['delta']),2,1,24000,16000,state)
                    await queue.put(pcm)
                elif kind == 'response.output_audio.done':
                    await feeder
                    break
                elif kind in ('error','session.closed'):
                    raise RuntimeError('provider')
        finally:
            feeder.cancel()
            await asyncio.gather(feeder,return_exceptions=True)
    finally:
        await queue.put(None)
        await conn.close()


async def blocks(q):
    if q == 0:
        yield b''.join(fixture(n) for n in (1,21,12))
        return
    queue = asyncio.Queue()
    task = asyncio.create_task(model_audio(q,queue))
    try:
        while True:
            pcm = await queue.get()
            if pcm is None:
                break
            yield pcm
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)


async def transmit(ws,p,q):
    source = blocks(q)
    disconnect = None
    try:
        buf = bytearray(await source.__anext__())
        await ws.send_json(dict(type='ready',side=SIDE,version=META['version']))
        resp = await ws.receive_json(timeout=6)
        phase = int(resp['phase'])
        assert 0 <= phase < 2*COUNT-2
        # After phase negotiation the only inbound event is a close.
        # Read it promptly so local stop releases the GPU and the session lock.
        disconnect = asyncio.create_task(ws.receive())
        start = time.monotonic()
        seq = 0
        tail = None
        codec = encoder()
        history = bytes(30*640)
        while seq < 1500:
            while len(buf) < 14*640 and tail is None:
                try:
                    buf.extend(await source.__anext__())
                except StopAsyncIteration:
                    tail = seq+(len(buf)+639)//640
                    if not tail:
                        raise RuntimeError('empty speech')
            if tail is not None and seq >= tail+30:
                break
            if ws.closed or disconnect.done():
                return
            # Render only a short time ahead. Include 600 ms of past and 200 ms of future context.
            await asyncio.sleep(max(0,start+(seq-8)/FPS-time.monotonic()))
            segment = bytes(buf[:14*640]).ljust(14*640,b'\0')
            window = np.frombuffer(history+segment,'<i2').astype(np.float32)/32768
            packets = batch(p,codec,phase,seq,window,tail)
            history = history[4*640:]+segment[:4*640]
            del buf[:4*640]
            for i, packet in enumerate(packets):
                await ws.send_bytes(packet[:HEADER.size]+segment[i*640:(i+1)*640]+packet[HEADER.size:])
            seq += 4
        if tail is None or seq < tail:
            raise ValueError('duration limit')
        await ws.send_json(dict(type='end',frames=seq,tail=tail))
        print('sent',q,seq,flush=True)
    finally:
        if disconnect is not None:
            disconnect.cancel()
            await asyncio.gather(disconnect,return_exceptions=True)
        await source.aclose()


async def stream(request):
    if request.headers.get('Origin') != ORIGIN or lock.locked():
        raise web.HTTPForbidden()
    ws = web.WebSocketResponse(max_msg_size=1024,compress=False)
    await ws.prepare(request)
    async with lock:
        try:
            msg = await ws.receive_json(timeout=5)
            if msg['version'] != META['version'] or msg['q'] not in (0,1,12,21):
                await ws.close(code=1008)
                return ws
            await asyncio.wait_for(transmit(ws,request.app['presenter'],msg['q']),42)
        except Exception as exc:
            print('stream failed',type(exc).__name__,flush=True)
            await ws.close(code=1011)
    return ws


if __name__ == '__main__':
    app = web.Application()
    app['presenter'] = load_model()
    app.router.add_get('/edge',stream)
    print('ready',META['version'][:12],flush=True)
    web.run_app(app,host='127.0.0.1',port=18779,access_log=None)

