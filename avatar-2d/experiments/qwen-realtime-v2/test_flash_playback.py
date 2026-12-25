"""Exercise the playback boundary using synthetic inputs only."""
import asyncio
import unittest
import base64
from provider import QwenConnection
from collections import Counter
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch
import gateway50 as gw


async def run_case(volume, text, playing, allowed, enabled):
    phrase = '海风实验室观测什么？'
    settings = dict(avatar_id='peizong', model='qwen-audio-3.1-realtime-flash', wake_word='云朵同学')
    http = Mock()
    context = http.post.return_value
    context.__aenter__ = AsyncMock(return_value=NS(raise_for_status=Mock(), json=AsyncMock(return_value=dict(text=text))))
    context.__aexit__ = AsyncMock(return_value=False)
    catalog = NS(standalone_question=lambda x: allowed and x == phrase)
    gateway = NS(settings=NS(value=settings), dlog=Mock(), http=http, lifecycle_counts=Counter(),
                 fay_runner=None, router=NS(m31=catalog))
    with patch.object(gw.kiosk, 'PEIZONG', True), patch.dict(gw.os.environ, PEIZONG_GUARDED_STOP='1',
                                                           PEIZONG_DIRECT_QUESTIONS=str(int(enabled))):
        session = gw.Session(gateway, NS(closed=False, send_json=AsyncMock()), 'fixture')
        session.provider = QwenConnection(model=settings['model'])
        session.provider.send = AsyncMock()
        session.turn = dict(id='first', source='voice')
        session.response = 'one'
        session.jobs['one'] = dict(id='one', turn=session.turn, text=playing, audio_bytes=48000)
        session.awake = session.wake_listening = session.playback_active = True
        original = b''
        for v in [volume] * 16 + [0] * 22:
            chunk = v.to_bytes(2, 'little', signed=True) * 320
            original += chunk
            await session.audio(chunk)
        if session.stop_cmd_task:
            await session.stop_cmd_task
        if session.background:
            await asyncio.gather(*session.background)
        interrupted = sum(call.args[0]['type'] == 'interrupted' for call in session.ws.send_json.await_args_list)
        sent = [base64.b64decode(a.kwargs['audio'], validate=True) for a in session.provider.send.await_args_list
                if a.args and a.args[0] == 'input_audio_buffer.append']
        return [http.post.call_count, interrupted, len(sent),
                bool(sent and b''.join(sent) == original),session.lifetime.counts['command_asr_errors']]


async def simulate():
    q, intro = '海风实验室观测什么？', '继续介绍展览'
    rows = {}
    for case, args in (
        ('simple', (3000, q, intro, True, True)),
        ('switch_off', (3000, q, intro, True, False)),
        ('quiet', (1000, q, intro, True, True)),
        ('incomplete', (3000, q[:5], intro, True, True)),
        ('echo', (3000, q, q, True, True)),
        ('not_in_role', (3000, q, intro, False, True)),
        ('stop', (3000, '停一下。', intro, False, True)),
        ('joint', (3000, '停一下，' + q, intro, True, True)),
    ):
        try:
            rows[case] = await run_case(*args)
        except AttributeError as exc:
            rows[case] = (type(exc).__name__, exc.name)
    return rows


class FlashPlayback(unittest.IsolatedAsyncioTestCase):
    async def test_streaming_connection_only_sends_the_authorized_utterance(self):
        # Exercise the real streaming API surface with only its network send stubbed.
        # A queue-shaped model double would hide missing append_pcm implementations.
        silent = [1, 0, 0, False, 0]
        forwarded = [1, 1, 1, True, 0]
        self.assertEqual(await simulate(), {
            'simple': forwarded, 'switch_off': silent, 'quiet': silent, 'incomplete': silent,
            'echo': silent, 'not_in_role': silent, 'stop': [1, 1, 0, False, 0], 'joint': forwarded,
        })
