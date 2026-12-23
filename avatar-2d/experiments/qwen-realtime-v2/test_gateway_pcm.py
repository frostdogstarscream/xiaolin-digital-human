"""Gateway WAV optimization must exactly preserve PCM values and the format fallback."""
import ast
import asyncio
import re
import time
from unittest.mock import Mock
from aiohttp import web
from pathlib import Path
import struct
import unittest
import numpy as np
from wake_gate import wav_bytes

source=Path(__file__).resolve().parents[2]/'service/local_asr_server.py'
node,=[f for f in ast.parse(source.read_bytes()).body if isinstance(f,ast.FunctionDef) and f.name=='gateway_pcm']
exec(compile(ast.Module(body=[node],type_ignores=[]),str(source),'exec'))


class GatewayPcmTests(unittest.TestCase):
    def test_pcm_exact(self):
        values=np.arange(-32768,32768,dtype='<i2')
        pcm=gateway_pcm(wav_bytes(values.tobytes()))
        self.assertEqual(pcm.dtype,np.float32)
        np.testing.assert_array_equal(pcm,values.astype(np.float32)/32768)

    def test_duration_bounds(self):
        for samples in (3199,480001):
            with self.assertRaises(ValueError):
                gateway_pcm(wav_bytes(bytes(samples*2)))

    def test_noncanonical_inputs_fall_back(self):
        data=wav_bytes(bytes(6400))
        for offset in (0,4,8,16,20,22,24,28,32,34,36,40):
            changed=bytearray(data)
            changed[offset]^=1
            self.assertIsNone(gateway_pcm(changed))
        self.assertIsNone(gateway_pcm(data[:-1]))
        self.assertIsNone(gateway_pcm(b'other format'))


class EndpointAsrTests(unittest.IsolatedAsyncioTestCase):
    async def test_zh_int8_only_for_endpoint_and_fp32_fallback(self):
        tree=ast.parse(source.read_bytes())
        tree.body=[n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Service']
        ns=dict(asyncio=asyncio,re=re,time=time,web=web,np=np,decode_audio=gateway_pcm)
        exec(compile(tree,str(source),'exec'),ns)
        svc=ns['Service']()
        svc.state='ready'
        main=svc.model=Mock()
        probe=svc.endpoint_model=Mock()
        main.generate.return_value=[{'text':'一般识别'}]
        probe.generate.return_value=[{'text':'语义识别'}]
        data=wav_bytes(b'\x00\x10'*6400)
        self.assertEqual((await svc.transcribe(data,endpoint=True))['text'],'语义识别')
        self.assertEqual(probe.generate.call_args.kwargs['language'],'zh')
        self.assertFalse(probe.generate.call_args.kwargs['use_itn'])
        self.assertEqual((await svc.transcribe(data))['text'],'一般识别')
        self.assertEqual(main.generate.call_args.kwargs['language'],'auto')
        self.assertTrue(main.generate.call_args.kwargs['use_itn'])
        svc.endpoint_model=None
        self.assertEqual((await svc.transcribe(data,endpoint=True))['text'],'一般识别')
        self.assertFalse(main.generate.call_args.kwargs['use_itn'])
        self.assertFalse(svc.busy)
