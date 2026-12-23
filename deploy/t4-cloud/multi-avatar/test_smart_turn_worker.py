"""Exercise the local endpoint protocol without loading model weights."""
import unittest
from unittest.mock import Mock
from aiohttp.test_utils import TestClient,TestServer
from smart_turn_worker import application


class WorkerTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_loopback_protocol_and_pcm(self):
        model=Mock()
        model.predict.return_value=.81
        header={'X-Avatar-Endpoint':'1'}
        async with TestClient(TestServer(application(model))) as client:
            for h,size,code in [({},6400,403),({**header,'Origin':'https://example.org'},6400,403),
                                (header,6398,400),(header,6401,400),(header,256002,413)]:
                reply=await client.post('/turn',data=bytes(size),headers=h)
                self.assertEqual(reply.status,code)
            model.predict.assert_not_called()
            reply=await client.post('/turn',data=bytes(256000),headers=header)
            self.assertEqual(reply.status,200)
            result=await reply.json()
            self.assertEqual(result['probability'],.81)
            self.assertEqual(set(result),{'probability','compute_ms'})
            model.predict.assert_called_once_with(bytes(256000))
