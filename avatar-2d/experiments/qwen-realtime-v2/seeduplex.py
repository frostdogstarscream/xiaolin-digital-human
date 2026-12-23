"""Doubao Seeduplex 3.0, microphone mode. Credentials are mounted server-side only."""
import asyncio
import audioop
import time
import base64
import contextlib
import json
import os
import uuid
from collections import deque
from pathlib import Path

from provider import ArrivalProtocol, ProviderError, SEED_MODEL, SEED_VOICE, PEIZONG_SEED_VOICE, read_event, ws_connect

ENDPOINT = 'wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue'
KEY_FILE = Path('/run/secrets/seeduplex.key')
ASR = 'conversation.item.input_audio_transcription.'


def seed_available():
    return os.getenv('XIAOLIN_SEED_VERIFIED') == '1' and KEY_FILE.is_file()


class SeedProtocol(ArrivalProtocol):
    def handle_redirect(self, uri):
        raise ProviderError('Seeduplex redirects are disabled')


class SeedConnection:
    def __init__(self, model=SEED_MODEL, instructions='', tools=None, voice=SEED_VOICE, **kwargs):
        if model != SEED_MODEL:
            raise ProviderError('Invalid Seeduplex model')
        if voice not in (SEED_VOICE, PEIZONG_SEED_VOICE):
            raise ProviderError('Invalid Seeduplex voice')
        self.config = dict(model='1.2.6.1', instructions=instructions, tools=tools or [],
                           audio=dict(input=dict(format=dict(type='pcm', rate=16000)),
                                      output=dict(format=dict(type='pcm_s16le', rate=24000), voice=voice)))
        self.ws = self.sender = None
        self.pending = deque()
        self.buffer = bytearray()
        self.track_input = os.getenv('PEIZONG_PREVIEW') == '1'
        self._last_in = self._last_out = self._last_tick = None
        self._pending_end = self._peak_bytes = self._late_ms = 0
        self._sent_wait_ms = None
        self.rid = self.item = None
        self.tool_results = []
        self.transcript = ''

    async def _send(self, kind, **values):
        await self.ws.send(json.dumps(dict(type=kind, event_id='evt_'+uuid.uuid4().hex, **values),
                                      ensure_ascii=False))

    async def connect(self):
        try:
            self.ws = await ws_connect(ENDPOINT, extra_headers={'X-Api-Key': KEY_FILE.read_text().strip()},
                create_protocol=SeedProtocol, open_timeout=12, close_timeout=2, max_size=8*1024*1024)
            self.request_id = self.ws.response_headers.get('X-Tt-Logid')
            await self._send('session.create', session=self.config)
            reply = await asyncio.wait_for(read_event(self.ws), 12)
            if reply.get('type') != 'session.created':
                raise ProviderError('Seeduplex session rejected')
            self.sender = asyncio.create_task(self._pump())
            return dict(voice=self.config["audio"]["output"]["voice"], model=SEED_MODEL)
        except BaseException as exc:
            await self.close()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise ProviderError('Seeduplex connection failed (%s)' % getattr(exc, 'status_code', 'session')) from None

    def input_stats(self, now):
        # Monotonic, per-turn counters only. No audio or transcript is persisted.
        def age(t):
            return round((now-t)*1000, 1) if t is not None else None
        metrics = dict(seed_in_tail_ms=age(self._last_in), seed_out_tail_ms=age(self._last_out),
                       seed_send_wait_ms=self._sent_wait_ms, seed_unsent_voice=self._pending_end>0,
                       seed_peak_buffer_ms=round(self._peak_bytes/32,1),
                       seed_buffer_ms=round(len(self.buffer)/32,1), seed_max_gap_ms=round(self._late_ms,1))
        self._peak_bytes=len(self.buffer)
        self._late_ms=0
        return metrics

    def _mark_input(self, block):
        if not self.track_input:
            return
        self._peak_bytes=max(self._peak_bytes,len(self.buffer)+len(block))
        for i in range(0,len(block),640):
            if audioop.rms(block[i:i+640],2)>=328:
                self._pending_end=len(self.buffer)+min(i+640,len(block))
                self._last_in=time.monotonic()
                self._sent_wait_ms=None

    async def _pump(self):
        # Real-time clock, including silence during playback / echo suppression.
        loop = asyncio.get_running_loop()
        deadline = loop.time()
        try:
            while True:
                # Preserve every voiced sample. Catch up a stalled sender gradually
                # with complete 20 ms packets, returning to realtime near the head.
                if self.track_input and len(self.buffer)>2560:
                    deadline=max(deadline+.012,loop.time())
                else:
                    deadline=max(deadline+.020,loop.time())
                await asyncio.sleep(max(0, deadline-loop.time()))
                block = self.buffer[:640]
                del self.buffer[:640]
                if self.track_input:
                    tick=time.monotonic()
                    if self._last_tick is not None:
                        self._late_ms=max(self._late_ms,(tick-self._last_tick)*1000)
                    self._last_tick=tick
                    if self._pending_end:
                        self._pending_end=max(0,self._pending_end-len(block))
                        if not self._pending_end:
                            self._last_out=tick
                            self._sent_wait_ms=round((tick-self._last_in)*1000,1)
                await self._send('input_audio_buffer.append',
                                 audio=base64.b64encode(block.ljust(640, b'\0')).decode())
        except Exception:
            await self.ws.close()

    async def update_vad(self, *args):
        # The duplex service decides its own endpoint, independent of Qwen VAD.
        return

    async def send(self, kind, **values):
        if kind == 'input_audio_buffer.append':
            block = base64.b64decode(values['audio'], validate=True)
            if len(self.buffer) + len(block) > 32000*20:
                raise ProviderError('Seeduplex input backlog')
            if self.track_input and not self.item and len(self.buffer)>=1280 and not any(block) and not any(self.buffer):
                return
            self._mark_input(block)
            self.buffer.extend(block)
        elif kind == 'input_audio_buffer.clear':
            self._pending_end=0
            self._last_in=self._last_out=self._sent_wait_ms=None
            self.buffer.clear()
        elif kind == 'response.cancel':
            self.tool_results.clear()
            await self._send(kind)
        elif kind == 'session.update':
            self.config.update(values['session'])
            await self._send(kind, session=self.config)
        elif kind == 'conversation.item.create':
            item = values['item']
            if item['type'] != 'function_call_output':
                raise ProviderError('Seeduplex requires microphone input')
            self.tool_results.append(dict(role='tool', call_id=item['call_id'],
                                     content=[dict(type='input_text', text=item['output'])]))
        elif kind == 'response.create' and self.tool_results:
            await self._send('conversation.item.create', items=self.tool_results)
            self.tool_results.clear()
        elif kind not in ('conversation.item.truncate', 'response.create'):
            raise ProviderError('Unsupported Seeduplex operation')

    def convert(self, e):
        k = e['type']
        meta = {key:e[key] for key in ('event_id', '_frame_at') if key in e}
        def emit(kind, **data):
            self.pending.append(dict(type=kind, **meta, **data))
        if k == 'error':
            code = str((e.get('error') or {}).get('code', ''))
            raise ProviderError('Seeduplex error ' + (code if code.isdigit() else 'unknown'))
        if k == 'session.closed':
            raise ProviderError('Seeduplex session ended')
        if k == ASR+'started':
            if e.get('item_id') and self.item==e['item_id']:return
            self.item = e.get('item_id') or uuid.uuid4().hex
            emit('input_audio_buffer.speech_started', item_id=self.item)
        elif k == ASR+'completed':
            if not self.item or (e.get('item_id') and e['item_id']!=self.item):return
            emit('input_audio_buffer.speech_stopped', item_id=self.item)
            emit(k, item_id=self.item, transcript=e.get('transcript') or e.get('text',''))
            self.item=None
        elif k.startswith('response.'):
            if k in ('response.done','response.canceled'):
                if self.rid:
                    emit('response.done', response=dict(id=self.rid,
                         status='completed' if k=='response.done' else 'cancelled'))
                    self.rid = None
                return
            if k not in ('response.output_audio.started','response.output_audio.delta','response.output_audio.done',
                         'response.output_text.delta','response.output_text.done','response.function_call_arguments.done'):
                return
            if not self.rid:
                self.rid = e.get('response_id') or uuid.uuid4().hex
                self.transcript = ''
                # No native response.created in this protocol. Preserve the actual signal.
                emit('response.created', response=dict(id=self.rid), _signal=k)
            if k == 'response.output_audio.delta':
                emit('response.audio.delta', response_id=self.rid, delta=e['delta'])
            elif k == 'response.output_audio.done':
                emit('response.audio.done', response_id=self.rid)
            elif k == 'response.output_text.delta':
                self.transcript += e['delta']
                emit('response.audio_transcript.delta', response_id=self.rid, delta=e['delta'])
            elif k == 'response.output_text.done':
                emit('response.audio_transcript.done', response_id=self.rid, transcript=e.get('text') or self.transcript)
            elif k == 'response.function_call_arguments.done':
                for item in e['items']:
                    emit(k, response_id=self.rid, name=item['name'], arguments=item['arguments'], call_id=item['call_id'])
                emit('response.done', response=dict(id=self.rid,status='completed'))
                self.rid = None

    async def receive(self):
        while not self.pending:
            self.convert(await read_event(self.ws))
        return self.pending.popleft()

    async def close(self):
        if self.sender:
            self.sender.cancel()
            await asyncio.gather(self.sender, return_exceptions=True)
            self.sender = None
        if self.ws:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(2):
                    await self._send('session.close')
                    while (await read_event(self.ws)).get('type') != 'session.closed':
                        pass
            await self.ws.close()
            self.ws = None
