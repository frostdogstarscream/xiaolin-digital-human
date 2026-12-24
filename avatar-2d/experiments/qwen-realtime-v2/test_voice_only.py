"""Headless protocol and PCM tests. Inputs are inert packet fixtures."""
import asyncio
import audioop
import base64
from types import SimpleNamespace
import subprocess
import sys
import unittest
from unittest.mock import AsyncMock

from voice_only import AudioConversation


class SpeechOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ports = []
        async def connect():
            port = SimpleNamespace(send=AsyncMock(), close=AsyncMock(), receive=AsyncMock())
            self.ports.append(port)
            return port
        self.recognize = AsyncMock(return_value={"text":"琥珀"})
        self.s = AudioConversation("studio-amber", "琥珀", connect, self.recognize, barge_ms=80)
        await self.s.listen(1)

    async def asyncTearDown(self):
        await self.s.close()

    async def wake(self):
        await self.s.detect_wake(bytes(1280), self.s.wake_epoch)
        self.assertTrue(self.s.awake)
        self.assertIs(self.s.provider, self.ports[-1])

    async def incoming(self, kind, **payload):
        self.s.provider.receive.return_value = dict(type=kind, **payload)
        return await self.s.receive()

    async def reply(self, rid="r", pcm=bytes(960*4), done=True):
        self.assertTrue(await self.incoming("response.created", response={"id":rid}))
        for raw in (pcm[:8], pcm[8:958], pcm[958:]):
            self.assertTrue(await self.incoming("response.audio.delta", response_id=rid,
                                               item_id="play", delta=base64.b64encode(raw).decode()))
        if done:
            self.assertTrue(await self.incoming("response.audio.done", response_id=rid))

    async def test_reject_false_wake_then_idle_reconnect(self):
        self.recognize.return_value = {"text":"不匹配"}
        await self.s.detect_wake(bytes(640), self.s.wake_epoch)
        self.assertFalse(self.ports)
        self.recognize.return_value = {"text":"琥珀"}
        await self.wake()
        first = self.s.provider
        old_token = self.s.connection_token
        self.assertFalse(await self.s.tick(self.s.wake_activity + 39.99))
        self.assertTrue(await self.s.tick(self.s.wake_activity + 40.01))
        self.assertFalse(self.s.awake)
        first.close.assert_awaited_once()
        await self.wake()
        self.assertIsNot(first, self.s.provider)
        self.assertFalse(await self.s.accept(old_token, None))
        await asyncio.gather(self.s.close(), self.s.close())
        self.ports[-1].close.assert_awaited_once()

    async def test_continuous_samples_and_exact_eof(self):
        await self.wake()
        pcm = bytes(range(256))*9 + bytes(2)
        await self.reply(pcm=pcm)
        await self.incoming("response.done", response={"id":"r"})
        self.assertFalse(await self.s.tick(self.s.wake_activity + 41))
        blocks = []
        while block := self.s.take(self.s.generation):
            blocks.append(block)
        self.assertEqual(b"".join(b.pcm for b in blocks), audioop.ratecv(pcm, 2, 1, 24000, 16000, None)[0])
        self.assertEqual(sum(b.start for b in blocks), 1)
        self.assertEqual(sum(b.end for b in blocks), 1)
        self.assertTrue(blocks[-1].end)
        self.assertTrue(self.s.idle.is_set())
        self.assertFalse(await self.incoming("response.created", response={"id":"r"}))
        self.assertFalse(await self.incoming("response.audio.delta", response_id="r", delta="AA=="))

    async def test_barge_replays_original_input_and_retires_pending_output(self):
        await self.wake()
        await self.reply(done=False)
        generation = self.s.generation
        self.assertTrue(self.s.take(generation).start)
        a, b = bytes(range(256))*5, bytes(reversed(range(256)))*5
        await self.s.audio(a)
        await self.s.audio(b)
        await asyncio.gather(*tuple(self.s.background))
        calls = self.s.provider.send.await_args_list
        self.assertEqual([c.args[0] for c in calls].count("response.cancel"), 1)
        self.assertEqual([c.kwargs["audio_end_ms"] for c in calls if c.args[0].endswith("truncate")], [20])
        self.assertEqual(b"".join(base64.b64decode(c.kwargs["audio"]) for c in calls
                                  if c.args[0].endswith("append")), a+b)
        self.assertIsNone(self.s.take(generation))
        self.assertFalse(await self.incoming("response.audio.done", response_id="r"))
        await self.reply(rid="r2")
        self.assertEqual(self.s.take(self.s.generation).response, "r2")

    async def test_wake_plus_question_sent_once_to_owned_socket(self):
        self.recognize.return_value = {"text":"琥珀，介绍一下"}
        await self.wake()
        self.s.provider.send.assert_awaited_once()
        args = self.s.provider.send.await_args
        self.assertTrue(args.kwargs["history"])
        self.assertEqual(base64.b64decode(args.kwargs["audio"]),bytes(1280))
        self.assertNotIn("wake_ready", self.s.counters)

    async def test_half_duplex_does_not_replay_echo_or_open_an_asr_service(self):
        self.s.voice_settings["barge_in_enabled"] = False
        await self.wake()
        await self.reply()
        while self.s.voice_queue_depth() > 1:
            self.s.take(self.s.generation)
        for _ in range(6):
            await self.s.audio(bytes(range(256))*5)
        self.assertEqual(self.s.voice_queue_depth(), 1)
        self.s.provider.send.assert_not_called()
        self.assertEqual(self.recognize.await_count, 1)

    def test_no_video_or_gpu_import_in_fresh_interpreter(self):
        import pathlib
        result = subprocess.run([sys.executable, "-B", "-c",
            "import sys,voice_only; print(sorted(set(sys.modules) & "
            "{'gateway50','torch','cv2','server.webrtc','aiortc','engine50','av','livetalking_media'}))"],
            capture_output=True, text=True, cwd=pathlib.Path(__file__).resolve().parent, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "[]")
