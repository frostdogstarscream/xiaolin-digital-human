"""Private, single-worker endpoint classifier for the unactivated Xiaolin experiment."""
import asyncio
import os
import re
import struct
from pathlib import Path
import numpy as np
import torch
from funasr import AutoModel
from adaptive_endpoint import classify


def build():
    torch.set_num_threads(3)
    m=AutoModel(model='/sense',device='cpu',ncpu=3,disable_update=True,
                trust_remote_code=False,disable_pbar=True,disable_log=True)
    torch.backends.quantized.engine='x86'
    m.model.eval()
    torch.ao.quantization.quantize_dynamic(m.model,{torch.nn.Linear},dtype=torch.qint8,inplace=True)
    return m


def recognize(model, pcm):
    samples=np.frombuffer(pcm,'<i2').astype(np.float32)/32768
    with torch.inference_mode():
        result=model.generate(input=samples,fs=16000,cache={},language='zh',use_itn=True)
    text=re.sub(r'<\|.*?\|>','',result[0]['text']).strip()
    return {'normal':b'N','hold':b'H'}.get(classify(text),b'?')


async def serve(model):
    lock=asyncio.Lock()
    async def respond(rx,tx):
        try:
            n,=struct.unpack('!I',await asyncio.wait_for(rx.readexactly(4),1))
            if lock.locked() or n%2 or not 6400<=n<=192000:
                return
            async with lock:
                pcm=await asyncio.wait_for(rx.readexactly(n),1)
                decision=await asyncio.to_thread(recognize,model,pcm)
                tx.write(decision)
                await tx.drain()
        except Exception:
            pass  # A disconnected or slow reader falls back to server VAD.
        finally:
            tx.close()
    await asyncio.to_thread(recognize,model,bytes(32000))
    path=Path('/ipc/recognizer.sock')
    os.umask(0o077)
    async with await asyncio.start_unix_server(respond,path=str(path),backlog=2) as server:
        await server.serve_forever()


if __name__=='__main__':
    asyncio.run(serve(build()))
