"""Optional loopback-only Pipecat Smart Turn v3 CPU probe. Never stores audio."""
import argparse
import asyncio
import hashlib
import time
import sys
from pathlib import Path

if sys.platform=='win32':
    sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'avatar-2d/tools'))
    from windows_runtime import prepare_runtime
    prepare_runtime()

import numpy as np

MODEL_SHA256='2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f'
SAMPLES=8*16000


class SmartTurn:
    def __init__(self,path):
        import torch
        import onnxruntime as ort
        from transformers import WhisperFeatureExtractor
        data=Path(path).read_bytes()
        if hashlib.sha256(data).hexdigest()!=MODEL_SHA256:
            raise ValueError('Expected official smart-turn-v3.2-cpu.onnx')
        torch.set_num_threads(2)
        opts=ort.SessionOptions()
        opts.intra_op_num_threads=2
        opts.inter_op_num_threads=1
        opts.add_session_config_entry('session.intra_op.allow_spinning','0')
        self.net=ort.InferenceSession(data,opts,providers=['CPUExecutionProvider'])
        self.features=WhisperFeatureExtractor(chunk_length=8)
        self.predict(bytes(16000))

    def predict(self,pcm):
        samples=np.frombuffer(pcm,dtype='<i2')[-SAMPLES:].astype(np.float32)/32768.
        padded=np.pad(samples,(SAMPLES-len(samples),0))
        features=self.features(padded,sampling_rate=16000,return_tensors='np',
                               max_length=SAMPLES,padding='max_length',truncation=True,
                               do_normalize=True).input_features
        prob=float(self.net.run(None,{'input_features':features})[0].item())
        if not 0<=prob<=1:
            raise ValueError('Bad score')
        return prob


def application(model):
    from aiohttp import web
    lock=asyncio.Lock()
    async def predict(request):
        if request.headers.get('X-Avatar-Endpoint')!='1' or request.headers.get('Origin'):
            raise web.HTTPForbidden()
        pcm=await request.read()
        if len(pcm)%2 or not 6400<=len(pcm)<=2*SAMPLES:
            raise web.HTTPBadRequest()
        if lock.locked():
            raise web.HTTPTooManyRequests()
        async with lock:
            start=time.perf_counter()
            prob=await asyncio.to_thread(model.predict,pcm)
            return web.json_response(dict(probability=prob,compute_ms=round((time.perf_counter()-start)*1000,2)))
    app=web.Application(client_max_size=2*SAMPLES+1)
    app.router.add_post('/turn',predict)
    return app


if __name__=='__main__':
    from aiohttp import web
    parser=argparse.ArgumentParser()
    parser.add_argument('model',type=Path)
    args=parser.parse_args()
    web.run_app(application(SmartTurn(args.model)),host='127.0.0.1',port=18781,access_log=None)
