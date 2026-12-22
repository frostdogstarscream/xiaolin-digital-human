import asyncio
import json
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import provider
import reply_trace


class FirstPacketTests(unittest.IsolatedAsyncioTestCase):
    def link(self):
        sock = SimpleNamespace(closed=False, response_headers={}, send=AsyncMock(), close=AsyncMock())
        sock.recv = AsyncMock(side_effect=[json.dumps({'type':'session.created'}),
            json.dumps({'type':'session.updated','session':{'enable_thinking':False}})])
        return sock

    async def test_no_payload_until_handoff_and_single_owner(self):
        warm = provider.QwenConnection()
        live = provider.QwenConnection(instructions='live')
        sock = self.link()
        with patch.object(provider,'api_key',return_value='fake'), patch.object(
                provider,'ws_connect',new=AsyncMock(return_value=sock)) as dial:
            await warm.open_link()
            sock.send.assert_not_called()
            self.assertTrue(live.take_link(warm))
            self.assertFalse(provider.QwenConnection().take_link(warm))
            await live.connect()
            await warm.close()
            sock.close.assert_not_called()
            await live.close()
            sock.close.assert_awaited_once()
            dial.assert_awaited_once()
            sent = json.loads(sock.send.await_args.args[0])['session']
            self.assertNotIn('enable_thinking', sent)
            self.assertEqual(sent['instructions'],'live')

    async def test_expired_mismatched_and_used_sessions_forbidden(self):
        live = provider.QwenConnection()
        for age,model,used,closed in [(4,provider.MODEL,False,False),(0,'other',False,False),
                                      (0,provider.MODEL,True,False),(0,provider.MODEL,False,True)]:
            warm = provider.QwenConnection(model=model)
            warm.ws=self.link()
            warm.ws.closed=closed
            warm._audio_started=used
            warm.opened_at=time.monotonic()-age
            self.assertFalse(live.take_link(warm))
            await warm.close()

    async def test_explicit_experiment_must_be_acknowledged(self):
        for ack in (True,False):
            sock=self.link()
            if not ack:
                sock.recv=AsyncMock(side_effect=['{"type":"session.created"}',
                    '{"type":"session.updated","session":{}}'])
            c=provider.QwenConnection()
            c.test_disable_thinking=True
            with patch.object(provider,'api_key',return_value='fake'), patch.object(
                    provider,'ws_connect',new=AsyncMock(return_value=sock)):
                if ack:
                    await c.connect()
                    await c.close()
                else:
                    with self.assertRaises(provider.ProviderError):
                        await c.connect()
                self.assertIs(json.loads(sock.send.await_args.args[0])['session']['enable_thinking'],False)
                sock.close.assert_awaited_once()

    async def test_probe_is_content_free_single_shot_and_does_not_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            for wait,expected in ((.01,0),(.5,1)):
                sock=self.link()
                pong=asyncio.get_running_loop().create_future()
                pong.set_result(None)
                sock.ping=AsyncMock(return_value=pong)
                conn=provider.QwenConnection(instructions='sensitive',tools=[{'sensitive':True}])
                t=time.monotonic()
                conn.ws,conn.opened_at,conn.preconnected,conn.speech_count=sock,t-10,False,3
                trace=reply_trace.ReplyTrace(directory,dict(id='t',source='voice'),provider.MODEL,
                        True,t-wait,t,{'_frame_at':t-wait})
                trace.watch_qwen(conn)
                await asyncio.sleep(.10)
                trace.finish('first_pcm')
                await reply_trace.drain()
                self.assertEqual(sock.ping.await_count,expected)
                self.assertEqual('probe_rtt_ms' in trace.data,bool(expected))
                self.assertNotIn('sensitive',json.dumps(trace.data))
                self.assertEqual(trace.data['speech_index'],3)
                self.assertIsNone(trace.socket)
                sock.send.assert_not_called()
