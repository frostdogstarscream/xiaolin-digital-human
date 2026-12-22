"""Keep stale ASR and empty provider events out of real-time timing comparisons."""
import asyncio
import base64
import time
import unittest

from probe_qwen_cadence import trial


class Connection:
    def __init__(self, match):
        self.match = match
        self.opened_at = time.monotonic()
        self.events = asyncio.Queue()
        self.packets = []

    async def send(self, kind, audio):
        packet = base64.b64decode(audio)
        self.packets.append(packet)
        if not any(packet):
            for kind, payload in (
                ('input_audio_buffer.speech_started', {'item_id':'current'}),
                ('conversation.item.input_audio_transcription.completed', {'item_id':'previous'}),
                ('input_audio_buffer.speech_stopped', {}),
                ('response.created', {}),
                ('conversation.item.input_audio_transcription.completed', {'item_id':self.match}),
                ('response.audio.delta', {'delta':base64.b64encode(b'\x10\x10'*320).decode()}),
                ('response.done', {'response':{'status':'completed'}})
            ):
                self.events.put_nowait(dict(type=kind, **payload))

    async def receive(self):
        return await self.events.get()


class CadenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_pcm_and_stale_asr(self):
        for size, item in ((20,'previous'), (40,'current'), (80,None)):
            c = Connection(item)
            pcm = b'\x10\x10'*1280
            times = await trial(c,pcm,size)
            self.assertTrue(all(len(p)==size*32 for p in c.packets))
            self.assertEqual(b''.join(c.packets),pcm+bytes(size*32))
            self.assertEqual(times[2]!='-',item=='current')
            self.assertEqual(times[4],times[5])
