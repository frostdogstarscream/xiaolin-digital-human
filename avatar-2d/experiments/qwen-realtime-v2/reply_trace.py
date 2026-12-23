"""Per-request, content-free timing. Never log the event, prompt, transcript or key."""
import asyncio
import json
import logging
import os
import re
from collections import deque
import time
from datetime import datetime, timezone
from pathlib import Path

LIMIT_MS = 1000


def _id(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,100}', value) else None


def _write(path, record):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size >= 8 * 1024 * 1024:
        path.replace(path.with_suffix('.jsonl.1'))
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), 'a') as f:
        f.write(json.dumps(record, separators=(',', ':')) + '\n')


class TimingWriter:
    """A single FIFO worker per gateway. Disk pressure never blocks media tasks."""

    def __init__(self, capacity=256):
        self.capacity = capacity
        self.queue = deque()
        self.task = None
        self.rejected = self.errors = 0

    def submit(self, path, row):
        if len(self.queue) >= self.capacity:
            self.rejected += 1
            return False
        self.queue.append((path, row))
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._run())
        return True

    async def _run(self):
        while self.queue:
            path, row = self.queue.popleft()
            try:
                await asyncio.to_thread(_write, path, row)
            except Exception as exc:
                self.errors += 1
                if self.errors in (1, 10, 100):
                    logging.getLogger('qwen').warning("Timing write failed (%s)", type(exc).__name__)

    async def drain(self):
        if self.task is not None and not self.task.done():
            await asyncio.shield(self.task)

    def status(self):
        return dict(pending=len(self.queue), rejected=self.rejected, errors=self.errors)


_writer = TimingWriter()
enqueue = _writer.submit
drain = _writer.drain
timing_writer_status = _writer.status


def write_playback(directory, fields, turn_id, validation, legacy_output=None):
    area = 'validation-timing' if validation else 'timing'
    output = Path(directory)/area if legacy_output is None or validation else legacy_output
    row = dict(fields, id=_id(fields.get('id')), turn_id=_id(turn_id),
               release_id=_id(os.getenv('MULTI_AVATAR_RELEASE_ID')), validation=validation)
    enqueue(output/'playback-metrics.jsonl', row)


def stamp(event, now):
    return event.get('_frame_at', now)


def slow_stage(data):
    """Largest observed interval, including network time upstream."""
    pcm = data.get('pcm_arrival_ms')
    if pcm is None or data.get('arrival_source') != 'websocket':
        return 'unresolved'
    signal = data.get('created_arrival_ms', pcm)
    spans = dict(before_signal=max(0, signal), signal_to_pcm=max(0, pcm-signal),
                 gateway_queue=max(0, data.get('pcm_queue_ms', 0)))
    args, resume = data.get('tool_args_at_ms'), data.get('resume_at_ms')
    if args is not None and resume is not None and signal <= args <= resume <= pcm:
        del spans['signal_to_pcm']
        spans.update(planning=args-signal, tools=resume-args, second_response=pcm-resume)
    return max(spans, key=spans.get)


class ReplyTrace:
    def __init__(self, directory, turn, model, validation, start, taken, event=None, provider_id=None):
        self.path = Path(directory) / ('validation-timing' if validation else 'timing')
        self.start = start
        self.last = taken
        self.interval = .025
        self.closed = self.warned = False
        self.probe = None
        self.socket = None
        self.data = dict(turn_id=_id(turn['id']), source=turn['source'], model=model,
                         release_id=_id(os.getenv('MULTI_AVATAR_RELEASE_ID')), validation=validation,
                         started_utc=datetime.fromtimestamp(time.time() - (time.monotonic()-start),
                         timezone.utc).isoformat(timespec='milliseconds'), limit_ms=LIMIT_MS,
                         provider_id=_id(provider_id), vad_ms=turn.get('vad_ms'), loop_lag_ms=0)
        if event is not None:
            self.data.update(stop_queue_ms=self.elapsed(taken), stop_event_id=_id(event.get('event_id')),
                             arrival_source='websocket' if '_frame_at' in event else 'consumer')
        else:
            self.data.update(arrival_source='text_request')
        self.timer = asyncio.get_running_loop().call_later(.025, self.tick)

    def elapsed(self, t):
        return round((t-self.start)*1000, 3)

    def mark(self, name):
        self.data[name+'_at_ms'] = self.elapsed(time.monotonic())

    def browser(self, metrics):
        if self.data.get('browser_reported'):
            return
        safe = {k:v for k,v in metrics.items()
                if k in ('tail_to_stop_ms','tail_to_first_sound_ms','tail_to_reply_ms','play_notice_to_sound_ms','audio_clock_ms',
                         'mic_packet_ms','mic_interval_p95_ms','mic_interval_max_ms')
                and type(v) is int and -5000 <= v <= 120000}
        if safe.get('tail_to_reply_ms',-1) < 0:
            return
        self.data['browser_reported'] = True
        row = dict(self.data,phase='browser',slow_reply=safe['tail_to_reply_ms'] > LIMIT_MS,**safe)
        if safe.get('audio_clock_ms',-1)>=0:
            row['clock_delta_ms'] = safe['tail_to_reply_ms'] - safe['audio_clock_ms']
        row['longest_stage'] = slow_stage(row)
        enqueue(self.path/'browser.jsonl', row)
        if row['slow_reply']:
            enqueue(self.path/'slow-browser.jsonl', row)

    def watch_qwen(self, provider):
        self.data.update(connection_age_ms=max(0, round((self.start-provider.opened_at)*1000)),
                         speech_index=provider.speech_count, preconnected=provider.preconnected,
                         instruction_chars=len(provider.instructions), tool_count=len(provider.tools),
                         thinking_off=getattr(provider,'test_disable_thinking',False))
        if self.data['source']=='voice':
            self.socket = provider.ws

    async def _ping(self, socket):
        # Control frame only. A quick pong measures the socket peer, not model health.
        try:
            started = time.monotonic()
            waiter = await socket.ping()
            await asyncio.wait_for(asyncio.shield(waiter), .8)
            if not self.closed:
                self.data['probe_rtt_ms'] = round((time.monotonic()-started)*1000, 2)
        except asyncio.TimeoutError:
            self.data['probe_timeout'] = True
        except Exception:
            self.data['probe_failed'] = True

    def tick(self):
        if self.closed:
            return
        now = time.monotonic()
        self.data['loop_lag_ms'] = max(self.data['loop_lag_ms'], round((now-self.last-self.interval)*1000, 3))
        self.last = now
        elapsed = self.elapsed(now)
        if self.socket is not None and elapsed >= 450 and self.probe is None:
            self.data['probe_at_ms'] = elapsed
            self.probe = asyncio.create_task(self._ping(self.socket))
        if not self.warned and elapsed > LIMIT_MS:
            self.warned = True
            enqueue(self.path/'slow-requests.jsonl', dict(self.data, phase='waiting', elapsed_ms=elapsed))
        self.interval = .025 if elapsed < 10000 else 1
        self.timer = asyncio.get_running_loop().call_later(self.interval, self.tick)

    def arrival(self, name, event):
        """Store first nonempty signals only. Never store speech or model text."""
        if name not in ('input_asr','output_text','voiced_pcm'):
            return
        self.data.setdefault(name+'_arrival_ms',self.elapsed(stamp(event,time.monotonic())))

    def created(self, event, now):
        if self.closed:
            return
        frame = stamp(event, now)
        if 'created_arrival_ms' not in self.data:
            self.data.update(created_arrival_ms=self.elapsed(frame), created_consumed_ms=self.elapsed(now),
                             created_queue_ms=round((now-frame)*1000, 3),
                             created_event_id=_id(event.get('event_id')),
                             created_signal=event.get('_signal', 'response.created'))
        if 'resume_at_ms' in self.data:
            self.data['resumed_created_at_ms'] = self.elapsed(frame)
        self.data['response_id'] = _id(event['response']['id'])

    def finish(self, phase, now=None, event=None):
        if self.closed:
            return
        self.closed = True
        self.timer.cancel()
        self.socket = None
        if self.probe:
            self.probe.cancel()
        now = time.monotonic() if now is None else now
        self.data['loop_lag_ms'] = max(self.data['loop_lag_ms'],round((now-self.last-self.interval)*1000,3))
        if event is not None:
            frame = stamp(event, now)
            self.data.update(pcm_arrival_ms=self.elapsed(frame), pcm_queue_ms=round((now-frame)*1000, 3))
            created = self.data.get('created_arrival_ms')
            if created is not None and self.data.get('arrival_source')=='websocket' and '_frame_at' in event:
                # A tool turn includes a second request. Do not bill the tool
                # round trip to the model's audio interval.
                if 'resume_at_ms' in self.data:
                    created = self.data.get('resumed_created_at_ms')
                if created is not None and created<=self.data['pcm_arrival_ms']:
                    self.data['signal_to_pcm_ms'] = round(self.data['pcm_arrival_ms']-created, 3)
        elapsed = self.elapsed(now)
        row = dict(self.data, phase=phase, elapsed_ms=elapsed, slow=elapsed > LIMIT_MS)
        row['longest_stage'] = slow_stage(row)
        enqueue(self.path/'requests.jsonl', row)
        if row['slow'] or self.warned:
            enqueue(self.path/'slow-requests.jsonl', row)

    def playback(self, started, parts):
        row = dict(self.data, phase='playing', stop_to_play_ms=self.elapsed(started), **parts)
        row['longest_stage'] = slow_stage(row)
        row['slow_playback'] = row['pcm_to_play_ms'] > LIMIT_MS
        enqueue(self.path/'playback.jsonl', row)
        if row['slow_playback']:
            enqueue(self.path/'slow-playback.jsonl', row)
