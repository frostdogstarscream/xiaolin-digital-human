"""Doubao Seeduplex 3.0, microphone mode. Credentials are mounted server-side only."""
import asyncio
import audioop
import time
import re
import base64
import contextlib
import json
import os
import uuid
from collections import deque
from pathlib import Path

from voice_input import InputWindow, PcmPacer
from seed_events import KioskReplies, ReplayedCommand, response_id
from provider import ArrivalProtocol, ProviderError, SEED_MODEL, SEED_VOICE, PEIZONG_SEED_VOICE, read_event, ws_connect

ENDPOINT = 'wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue'
KEY_FILE = Path('/run/secrets/seeduplex.key')
ASR = 'conversation.item.input_audio_transcription.'


def seed_available():
    return os.getenv('XIAOLIN_SEED_VERIFIED') == '1' and KEY_FILE.is_file()


class SeedProtocol(ArrivalProtocol):
    def handle_redirect(self, uri):
        raise ProviderError('Seeduplex redirects are disabled')


class AudioClock:
    """Monotonic milliseconds since dial, never retain audio or transcripts."""
    def __init__(self):
        self.start = time.monotonic()
        self.marks = {}
        self.gaps = deque(maxlen=500)
        self.depths = deque(maxlen=500)
        self.total = self.pad = self.maximum = self.accepted = self.removed = 0
        self.last = self.history_end = 0

    def now(self):
        return round((time.monotonic()-self.start)*1000, 2)

    def enqueue(self, length, depth, history=False):
        self.accepted += length
        self.marks['enqueue'] = self.now()
        self.maximum = max(depth, self.maximum)
        self.depths.append(depth)
        if history:
            self.history_end = self.accepted
            self.marks['history_ms'] = self.marks.get('history_ms', 0) + length/32

    def sent(self, count, late, voiced):
        now = self.now()
        if self.last:
            self.gaps.append(round(now-self.last, 2))
        self.last = now
        self.total += 640
        self.pad += 640-count
        self.removed += count
        self.marks['max_late'] = max(self.marks.get('max_late', 0), round(late*1000, 2))
        if voiced:
            self.marks['last_voice_tx'] = now
        if self.history_end and self.removed >= self.history_end:
            self.marks['history_sent'] = now
            self.history_end = 0

    def snapshot(self, depth):
        def p95(values):
            return sorted(values)[int((len(values)-1)*.95)] if values else 0
        return dict(self.marks, sent=self.last, depth_ms=depth/32, max_ms=self.maximum/32,
                    depth95_ms=p95(self.depths)/32, gap95_ms=p95(self.gaps),
                    gap_max_ms=max(self.gaps, default=0), pad_pct=round(100*self.pad/max(1,self.total),2),
                    sent_ms=self.total/32, accepted_ms=self.accepted/32)


def overlap_intent(text, reference, final=False):
    """Wait for a meaningful ASR hypothesis, rather than triggering on energy."""
    clean = lambda value: re.sub(r'[^\w]', '', value).lower()
    value = clean(text)
    if not value:
        return 'ignore' if final else 'wait'
    if len(value)>=2 and value in clean(reference):
        return 'ignore' if final else 'wait'
    if re.fullmatch(r'(嗯+|哦+|啊+|好的?|对+|是的|好吧|知道了|行)', value):
        return 'ignore' if final else 'wait'
    if re.match(r'^(停|等等|等一下|稍等|别说了|暂停|打住)', value):
        return 'interrupt'
    return 'interrupt' if final or len(value)>=2 else 'wait'


class SeedConnection:
    def __init__(self, model=SEED_MODEL, instructions='', tools=None, voice=SEED_VOICE, **kwargs):
        if model != SEED_MODEL:
            raise ProviderError('Invalid Seeduplex model')
        if voice not in (SEED_VOICE, PEIZONG_SEED_VOICE):
            raise ProviderError('Invalid Seeduplex voice')
        self.config = dict(model='1.2.6.1', instructions=instructions, tools=tools or [],
                           audio=dict(input=dict(format=dict(type='pcm', rate=16000)),
                                      output=dict(format=dict(type='pcm_s16le', rate=24000), voice=voice)))
        self.clock = AudioClock() if os.getenv('XIAOLIN_SEED_STATS') == '1' else None
        self.live = os.getenv('XIAOLIN_SEED_LIVE') == '1'
        self.ws = self.sender = None
        self.pending = deque()
        self.buffer = bytearray()
        self.track_input = os.getenv('PEIZONG_PREVIEW') == '1'
        self.kiosk_replies = KioskReplies() if self.track_input else None
        self.input_window = InputWindow() if self.track_input else None
        self._new_mic = False
        self.command_replay = None
        self._close_task = None
        self.input_shielded = None
        self._last_in = self._last_out = self._last_tick = None
        self.voiced_blocks = 0
        self._pending_end = self._peak_bytes = self._late_ms = 0
        self._sent_wait_ms = None
        self.rid = self.item = None
        self.duplex = False
        self.endpoint = None
        self.retired = deque(maxlen=128)
        self.inputs = deque(maxlen=128)
        self.cancel_wait = deque(maxlen=16)
        self.local_stop_until = 0.
        self.audio_owner = None
        self.ignore_output = False
        self.output_ended = False
        self.overlap = None
        self.tool_results = []
        self.transcript = ''

    SEND_TIMEOUT = 5

    async def _send(self, kind, **values):
        async with asyncio.timeout(self.SEND_TIMEOUT):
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
            if self.clock:
                self.clock.marks['connected'] = self.clock.now()
            self.sender = asyncio.create_task(self._pump())
            return dict(voice=self.config["audio"]["output"]["voice"], model=SEED_MODEL)
        except BaseException as exc:
            await self.close()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise ProviderError('Seeduplex connection failed (%s)' % getattr(exc, 'status_code', 'session')) from None

    def new_kiosk_connection(self, *, catalog_topic=None):
        """Keep the verified voice and library, with at most one approved topic."""
        if not self.kiosk_replies or self.duplex or self.endpoint or self.config.get('tools'):
            return None
        instructions = self.config['instructions'].removesuffix(getattr(self, '_topic_note', ''))
        fresh = SeedConnection(instructions=instructions, voice=self.config['audio']['output']['voice'])
        if catalog_topic:
            # Only the title selected by StudioLibrary.exact_topic is eligible.
            # Never inject free-form ASR, a transcript, or another visitor's data.
            fresh._topic_note = ('\n刚才来宾已叫停关于“' + catalog_topic +
                                 '”的讲解。仅在来宾追问或要求继续时参考这个主题，优先回答当前问题。')
            fresh.config['instructions'] += fresh._topic_note
        fresh.input_shielded = self.input_shielded
        fresh.playing_reference = getattr(self, 'playing_reference', None)
        fresh.endpoint_mode = 'seed_native'
        fresh._new_mic = True
        return fresh

    def retry_current_input(self):
        """Retain only the current visit's approved topic across one retry."""
        fresh = self.new_kiosk_connection()
        if fresh:
            fresh._topic_note = getattr(self, '_topic_note', '')
            fresh.config['instructions'] = self.config['instructions']
        return fresh

    def input_progress(self):
        # Do not count silent heartbeat packets as progress on a question.
        return self._last_in, self._last_out, self._pending_end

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
        if not self.duplex:
            now = time.monotonic()
            last = self.input_window.last_voice
            if not self.item and not self._pending_end and last is not None and now-last >= 2.:
                self.input_window.clear()
            self.input_window.feed(block,now)
        # The gateway has already gated silence. Even an onset quieter
        # than the timing threshold must invalidate a speculative handoff.
        if any(block):
            self.voiced_blocks += 1
        self._peak_bytes=max(self._peak_bytes,len(self.buffer)+len(block))
        for i in range(0,len(block),640):
            if audioop.rms(block[i:i+640],2)>=328:
                self._pending_end=len(self.buffer)+min(i+640,len(block))
                self._last_in=time.monotonic()
                self._sent_wait_ms=None

    async def _pump(self):
        # Real-time clock, including silence during playback / echo suppression.
        loop = asyncio.get_running_loop()
        pacer = PcmPacer()
        deadline = loop.time()
        try:
            while True:
                # Preserve every voiced sample. Catch up a stalled sender gradually
                # with complete 20 ms packets, returning to realtime near the head.
                deadline = pacer.deadline(deadline, loop.time(), len(self.buffer), catch_up=self.track_input)
                await asyncio.sleep(max(0, deadline-loop.time()))
                block = pacer.take(self.buffer)
                if self.track_input:
                    tick=time.monotonic()
                    if self._last_tick is not None:
                        self._late_ms=max(self._late_ms,(tick-self._last_tick)*1000)
                    self._last_tick=tick
                    if self.command_replay:
                        self.command_replay.remaining -= len(block)
                        if self.command_replay.remaining <= 0 and not self.command_replay.start:
                            self.command_replay = None
                    if self._pending_end:
                        self._pending_end=max(0,self._pending_end-len(block))
                        if not self._pending_end:
                            self._last_out=tick
                            self._sent_wait_ms=round((tick-self._last_in)*1000,1)
                await self._send('input_audio_buffer.append',
                                 audio=base64.b64encode(pacer.pad(block)).decode())
                if self.clock:
                    self.clock.sent(len(block), loop.time()-deadline, audioop.rms(block, 2)>328)
        except Exception:
            await self.ws.close()

    async def update_vad(self, *args):
        # The duplex service decides its own endpoint, independent of Qwen VAD.
        return

    async def send(self, kind, **values):
        if kind == 'input_audio_buffer.append':
            self.append_pcm(base64.b64decode(values['audio'], validate=True), values.get('history'))
        elif kind == 'input_audio_buffer.clear':
            if self.clock:
                self.clock.removed += len(self.buffer)
                voiced = sum(audioop.rms(self.buffer[n:n+640],2)>160 for n in range(0,len(self.buffer),640))
                self.clock.marks['cleared_voiced_blocks'] = self.clock.marks.get('cleared_voiced_blocks',0)+voiced
                self.clock.marks['cleared_ms'] = self.clock.marks.get('cleared_ms',0)+len(self.buffer)/32
            self._pending_end=0
            if self.input_window:self.input_window.clear()
            self.command_replay=None
            self._last_in=self._last_out=self._sent_wait_ms=None
            self.buffer.clear()
        elif kind == 'response.cancel':
            if self.duplex:
                if not self.rid or values.get('owner',self.rid)!=self.rid:
                    return
                self.cancel_wait.append(self.rid)
                self.retire()
                self.ignore_output=True
            elif self.kiosk_replies:
                if values.get('owner',self.rid) != self.rid:
                    return
                self.kiosk_replies.cancel(self.rid)
                self.rid = None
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
            # Detach before awaiting the socket. Cancellation or a new turn
            # can populate the next batch while this one is being written.
            pending, self.tool_results = self.tool_results, []
            await self._send('conversation.item.create', items=pending)
        elif kind not in ('conversation.item.truncate', 'response.create'):
            raise ProviderError('Unsupported Seeduplex operation')

    def append_pcm(self, block, history=False, *, command_prefixes=()):
        if self._new_mic and any(block):
            self._new_mic=False
            if history and not command_prefixes and not self.buffer:
                # A fresh socket can receive the first syllable at sample 0.
                # Supply a short quiet pre-roll only when the mic has none.
                lead=next((i for i in range(0,len(block),640) if any(block[i:i+640])),0)
                if lead<160*32:
                    block=bytes(160*32-lead)+block
        if len(self.buffer)+len(block)>32000*20:
            raise ProviderError('Seeduplex input backlog')
        # Keep two 20 ms blocks for scheduling jitter. Never discard queued
        # samples, nonzero input, wake history or any part of an active item.
        if (self.live and not history and len(self.buffer)>=40*32 and not any(block)
                and not self.item and not any(self.buffer)):
            if self.clock:
                m=self.clock.marks
                m['idle_recovered_ms']=m.get('idle_recovered_ms',0)+len(block)/32
            return
        if self.track_input and not self.item and len(self.buffer)>=1280 and not any(block) and not any(self.buffer):
            return
        self._mark_input(block)
        if command_prefixes and history and self.kiosk_replies and not self.duplex:
            self.command_replay = ReplayedCommand(command_prefixes, self._pending_end)
        self.buffer.extend(block)
        if self.clock:
            self.clock.enqueue(len(block),len(self.buffer),history)

    def retire(self):
        if self.rid:
            self.retired.append(self.rid)
        self.rid = self.audio_owner = None
        self.tool_results.clear()

    def accept_input(self):
        self.retire()
        self.ignore_output = False
        self.overlap = None

    def route_response(self, e):
        # In 1.2.6.1 audio deltas are anonymous. Only a tagged audio.started
        # can open the gate; untagged cancellation ACKs never end a new turn.
        k=e['type']
        rid=e.get('response_id') or (e.get('response') or {}).get('id')
        if k=='response.canceled':
            if rid in self.cancel_wait:
                self.cancel_wait.remove(rid)
            elif not rid and self.cancel_wait:
                self.cancel_wait.popleft()
            return False
        if self.ignore_output or rid in self.retired:
            return False
        if k=='response.done':
            return bool(self.rid and self.output_ended and (not rid or rid==self.rid))
        if k=='response.output_audio.delta':
            return bool(self.audio_owner and self.audio_owner==self.rid and (not rid or rid==self.rid))
        if not rid or (self.rid and rid!=self.rid):
            return False
        if k=='response.output_audio.started':
            if self.output_ended and self.rid:
                return False
            self.audio_owner=rid
        elif k=='response.output_audio.done':
            if self.audio_owner!=rid:
                return False
            self.audio_owner=None
            self.output_ended=True
        return True

    def convert(self, e):
        k = e['type']
        if getattr(self,'clock',None):
            m = self.clock.marks
            now = round((e.get('_frame_at',time.monotonic())-self.clock.start)*1000,2)
            if k == ASR+'started':
                for key in ('native_first','native_first_at','pcm','voiced','lead_bytes','first_bytes','transcribed','commit_at'):
                    m.pop(key,None)
                m['asr_start'] = now
            if k == ASR+'completed':
                m['transcribed'] = now
            if k.startswith('response.output_') or k=='response.function_call_arguments.done':
                m.setdefault('native_first',k)
                m.setdefault('native_first_at',now)
            if k=='response.output_audio.delta' and 'voiced' not in m:
                pcm = base64.b64decode(e['delta'])
                m.setdefault('pcm',now)
                m.setdefault('first_bytes',len(pcm))
                for offset in range(0,len(pcm),480):
                    if audioop.rms(pcm[offset:offset+480],2)>160:
                        m['voiced'] = now
                        break
                    m['lead_bytes'] = m.get('lead_bytes',0)+len(pcm[offset:offset+480])
        meta = {key:e[key] for key in ('event_id', '_frame_at') if key in e}
        def emit(kind, **data):
            self.pending.append(dict(type=kind, **meta, **data))
        if k == 'error':
            code = str((e.get('error') or {}).get('code', ''))
            raise ProviderError('Seeduplex error ' + (code if code.isdigit() else 'unknown'))
        if k == 'session.closed':
            raise ProviderError('Seeduplex session ended')
        duplex=getattr(self,'duplex',False)
        guard = None if duplex else getattr(self, 'kiosk_replies', None)
        if (getattr(self,'endpoint',None) and k in (ASR+'completed',ASR+'failed')
                and self.item and self.item==e.get('item_id')):
            self.endpoint.reset()
        if k == ASR+'started':
            if e.get('item_id') and self.item==e['item_id']:return
            if duplex and not e.get('item_id'):return
            if (duplex or guard) and e.get('item_id') in self.inputs:return
            if guard and self.input_shielded and self.input_shielded():
                return
            self.item = e.get('item_id') or uuid.uuid4().hex
            if duplex or guard:
                self.inputs.append(self.item)
            if guard:
                guard.next_input(self.rid)
                self.rid=None
                self.tool_results.clear()
                if self.command_replay:
                    if self.command_replay.hold(self.item, meta):
                        return
                    self.command_replay = None
            if duplex:
                reference=self.playing_reference()
                if time.monotonic()<self.local_stop_until:
                    reference=reference or ''
                if reference is not None:
                    self.overlap=reference
                    return
                self.accept_input()
            emit('input_audio_buffer.speech_started', item_id=self.item)
        elif (duplex or guard) and k==ASR+'failed':
            if not self.item or (e.get('item_id') and e['item_id']!=self.item):
                return
            failed=self.item
            if guard and self.command_replay:
                if self.command_replay.start:
                    self.pending.append(self.command_replay.start)
                self.command_replay = None
            self.item=None
            if self.overlap is not None:
                self.overlap=None
                return
            if guard:
                guard.muted=True
                guard.release(self.rid)
                self.rid=None
            emit('seed.asr_failed', item_id=failed)
        elif k in (ASR+'completed',ASR+'delta'):
            if duplex:
                if not self.item or self.item!=e.get('item_id'):return
                if self.overlap is not None:
                    text=e.get('delta') or e.get('text') or e.get('transcript') or ''
                    decision=overlap_intent(text,self.overlap,k==ASR+'completed')
                    if time.monotonic()<self.local_stop_until and text.strip(' ，。！!？?') in ('停','等等','停一下','等一下','暂停','别说了','先停一下'):
                        decision='ignore' if k==ASR+'completed' else 'wait'
                    if decision=='wait':return
                    if decision=='ignore':
                        self.item=self.overlap=None
                        self.ignore_output=not bool(self.rid)
                        return
                    self.accept_input()
                    emit('input_audio_buffer.speech_started',item_id=self.item,overlap=True)
            if k!=ASR+'completed':return
            if not self.item or (e.get('item_id') and e['item_id']!=self.item):return
            if guard and self.command_replay and self.command_replay.start:
                replay, self.command_replay = self.command_replay, None
                if replay.duplicate(e.get('transcript') or e.get('text')):
                    # This item is the prefix we just executed. The next ASR
                    # start opens the actual question, with its own item id.
                    self.item = None
                    guard.muted = True
                    return
                self.pending.append(replay.start)
            emit('input_audio_buffer.speech_stopped', item_id=self.item)
            emit(k, item_id=self.item, transcript=e.get('transcript') or e.get('text',''))
            self.item=None
        elif k.startswith('response.'):
            if duplex and not self.route_response(e):return
            if guard and not guard.accept(e,self.rid):return
            if (guard and self.command_replay and self.command_replay.start
                    and k.startswith(('response.output_', 'response.function_call_'))):
                # Never hold the UI behind a provider that started replying
                # before emitting the final transcript.
                self.pending.append(self.command_replay.start)
                self.command_replay = None
            if k in ('response.done','response.canceled'):
                if self.rid:
                    emit('response.done', response=dict(id=self.rid,
                         status='completed' if k=='response.done' else 'cancelled'))
                    if duplex:self.retire()
                    else:
                        if guard:guard.release(self.rid)
                        self.rid = None
                return
            if k not in ('response.output_audio.started','response.output_audio.delta','response.output_audio.done',
                         'response.output_text.delta','response.output_text.done','response.function_call_arguments.done'):
                return
            if not self.rid:
                self.output_ended=False
                self.rid = response_id(e) or uuid.uuid4().hex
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
                if duplex:self.retire()
                else:
                    if guard:guard.release(self.rid)
                    self.rid = None

    async def receive(self):
        while not self.pending:
            self.convert(await read_event(self.ws))
        return self.pending.popleft()

    async def close(self):
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._close())
        await asyncio.shield(self._close_task)

    async def _close(self):
        if self.input_window:self.input_window.clear()
        if self.endpoint:self.endpoint.reset()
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
            ws,self.ws = self.ws,None
            try:
                await asyncio.wait_for(ws.close(), timeout=3)
            except Exception:
                transport=getattr(ws, 'transport', None)
                if transport:transport.abort()
        self.buffer.clear()
        self.pending.clear()
        self.command_replay = None
        self.tool_results.clear()
        self.transcript = ''
