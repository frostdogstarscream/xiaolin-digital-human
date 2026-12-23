"""Save a reproducible offline fixture from an isolated, forwarded lab endpoint."""
import asyncio
import json
import struct
import sys
import time

import aiohttp
import av
from edge_format import index, FPS
from local_player import SITE


async def record(q=0):
    clip = json.loads((SITE/'clip.json').read_text())
    phase = 0
    t = time.perf_counter()
    dec = av.CodecContext.create('h264','r')
    dec.thread_count = 1
    packets = []
    rx = []
    async with aiohttp.ClientSession() as client:
        async with client.ws_connect('http://127.0.0.1:18779/edge',origin='http://127.0.0.1:18780',receive_timeout=16) as ws:
            await ws.send_json(dict(version=clip['version'],q=q))
            head = await ws.receive_json()
            assert head['version'] == clip['version']
            await ws.send_json(dict(phase=phase))
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.BINARY:
                    b = msg.data
                    seq, pose, x, y, key = struct.unpack_from('<IHHHB',b)
                    assert seq == len(packets) and pose == index(seq+phase)
                    assert x+head['side'] <= 1080 and y+head['side'] <= 1920
                    frame, = dec.decode(av.Packet(b[651:]))
                    assert frame.width == frame.height == head['side']
                    packets.append(b)
                    rx.append(round(1000*(time.perf_counter()-t),1))
                elif msg.type == aiohttp.WSMsgType.TEXT:
                    end = msg.json()
                    if end['type'] != 'end' or not packets or len(packets) != end['frames']:
                        raise RuntimeError('incomplete stream')
                    break
            else:
                raise RuntimeError('unexpected disconnect')
    stats = dict(q=q,frames=len(packets),bytes=sum(map(len,packets)),first=rx[0],last=rx[-1],
                 kbps=round(sum(map(len,packets))*8*FPS/len(packets)/1000,1),
                 pose_errors=0,version=clip['version'],phase=phase,side=head['side'])
    print(stats)
    (SITE.parent/f'rx{q}.json').write_text(json.dumps(dict(**stats,rx=rx)))
    raw = json.dumps(stats).encode()
    (SITE/f'turn{q}.bin').write_bytes(struct.pack('<I',len(raw))+raw+
            b''.join(struct.pack('<I',len(b))+b for b in packets))


if __name__ == '__main__':
    for arg in sys.argv[1:] or ['0']:
        asyncio.run(record(int(arg)))
