"""Protect unfinished phrases. Pass ordinary audio through without padding or pacing changes."""
import asyncio
import audioop
import re
import struct
import time

SOCKET = '/formal/validation-logs/endpoint/recognizer.sock'
HOLD_MS = 1120


def classify(text):
    """Only high-confidence dangling syntax gets extra time. No early endpoint."""
    words = re.sub(r'[\s，。！？、；：,.?!;:]+$', '', text.strip())
    if not words:
        return 'fallback'
    if re.fullmatch(r'(?:请你?|麻烦你?)(?:简短|简单|简要|简洁|直接|用一句话)(?:地)?回答(?:一下)?', words):
        return 'hold'
    if re.search(r'(然后|还有|另外|接下来|但是|不过|以及|因为|如果|假如|请问|请|关于|比如|想要|'
                 r'分别|或者|并且|比如说|就是说|和|把|嗯|呃)$', words):
        return 'hold'
    if re.fullmatch(r'(?:我想|能不能|请|请你|麻烦|麻烦你|你能|可以|能否)*'
                    r'(?:帮我(?:把|吧)?|给我|告诉我|我想|我要|问|介绍|说|解释|推荐|讲|翻译|描述|总结)(?:一下)?',words):
        return 'hold'
    if (words.startswith(('如果','假如','要是','因为','虽然'))
            and not re.search(r'那么|怎么|什么|所以|但是|如何|是否|哪|吗|呢|请.{2,}|怎么办|[，,。]',words)):
        return 'hold'
    return 'normal'


def classify_short(text):
    verdict = classify(text)
    if verdict != 'normal':
        return verdict
    words = re.sub(r'[\s，。！？、；：,.?!;:]+$', '', text.strip())
    if re.search(r'(吗|呢|等于几|多少|百分之几|哪[边里儿]|什么|哪[边里儿]升起|几点了)$',words):
        return 'complete'
    return 'normal'


async def recognize(pcm):
    rx, tx = await asyncio.open_unix_connection(SOCKET)
    try:
        tx.write(struct.pack('!I',len(pcm))+pcm)
        await tx.drain()
        answer = await rx.readexactly(1)
        return {b'H':'hold', b'N':'normal'}.get(answer,'fallback')
    finally:
        tx.close()


class SeedEndpoint:
    """Observe only. Never withhold PCM, and never commit on a fixed silence alone."""
    def __init__(self, provider, recognize):
        self.provider, self.recognize = provider, recognize
        self.seq = 0
        self.task = None
        self.reset()

    def reset(self):
        self.seq += 1
        if self.task and not self.task.done():
            self.task.cancel()
        self.task = None
        self.pcm = bytearray()
        self.silent = self.active = 0
        self.committed = False

    def feed(self, block):
        if self.committed:
            return
        if audioop.rms(block, 2) > 200:
            self.seq += 1
            self.silent = 0
            self.active += len(block)
        elif self.active:
            self.silent += len(block)
        else:
            return
        if len(self.pcm) >= 8*32000:
            return
        self.pcm.extend(block)
        if (self.active>=320*32 and 200*32<=self.silent<300*32 and self.provider.item
                and not self.provider.rid and not (self.task and not self.task.done())):
            self.task=asyncio.create_task(self.check(self.seq,self.provider.item,bytes(self.pcm)))

    async def check(self, seq, item, pcm):
        try:
            verdict=await asyncio.wait_for(self.recognize(pcm),.48)
            p=self.provider
            if (verdict!='complete' or seq!=self.seq or self.committed or not item or item!=p.item
                    or p.rid or p.overlap is not None or len(p.buffer)>60*32
                    or self.silent<400*32 or self.silent>700*32 or p.ignore_output):
                return
            self.committed=True
            await p._send('input_audio_buffer.commit')
            if p.clock:p.clock.marks['commit_at']=p.clock.now()
        except Exception:
            # The upstream session continues native detection.
            return


class AdaptiveEndpoint:
    """One per test session. The model owns the normal 600 ms boundary."""
    probe_timeout = .36
    def __init__(self, lookup=recognize):
        self.lookup = lookup
        self.task = None
        self.reset()

    def reset(self):
        if self.task is not None:
            self.task.cancel()
        self.task = None
        self.tail = bytearray()
        self.held = bytearray()
        self.voice = self.pause = self.resume_count = self.holds = 0
        self.decision = {}
        self.done = False

    async def _probe(self, pcm):
        start = time.monotonic()
        try:
            verdict = await asyncio.wait_for(self.lookup(pcm),self.probe_timeout)
        except asyncio.TimeoutError:
            verdict = 'timeout'
        except Exception:
            verdict = 'fallback'
        return verdict,round((time.monotonic()-start)*1000)

    def feed(self, raw, speaking):
        if self.done or len(raw) not in (640,1280,2560):
            packet = bytes(self.held)+raw
            self.held.clear()
            if not self.done:
                self.done = True
                if self.task is not None:
                    self.task.cancel()
            return packet
        ms = len(raw)//32
        self.tail.extend(raw)
        del self.tail[:-32*6000]
        quiet = all(audioop.rms(raw[i:i+640],2)<245 for i in range(0,len(raw),640))
        if not quiet or not speaking:
            if not quiet:
                self.voice += ms
            if self.task is not None:
                self.task.cancel()
                self.task = None
                self.resume_count += 1
            # No inserted zeros. Preserve the leading edge and low-level onset.
            packet = bytes(self.held[-80*32:])+raw
            self.held.clear()
            self.pause = 0
            self.decision = {}
            return packet
        if self.voice < 280:
            return raw
        self.pause += ms
        if self.task is None:
            self.task = asyncio.create_task(self._probe(bytes(self.tail)))
        # Find a hold before too much silence has already reached server VAD.
        # Ordinary and late decisions never stall a microphone packet.
        if self.pause <= 160 or (not self.task.done() and self.pause <= 320):
            return raw
        if not self.decision:
            verdict, cost = 'fallback', None
            if self.task.done() and not self.task.cancelled():
                verdict, cost = self.task.result()
            else:
                self.task.cancel()
            self.decision = dict(endpoint_path=verdict, endpoint_asr_ms=cost,
                                 endpoint_wait_ms=HOLD_MS if verdict=='hold' else 600)
            if verdict=='hold':
                self.holds += 1
        if self.decision['endpoint_path'] != 'hold':
            return raw
        self.held.extend(raw)
        if self.pause < HOLD_MS:
            return b''
        self.done = True
        # Release actual quiet PCM, never manufacture speech or trigger response.create.
        sent_ms = self.pause - len(self.held)//32
        block = bytes(self.held[-(600-sent_ms)*32:])
        self.held.clear()
        return block

    def stopped(self):
        result = dict(self.decision,endpoint_resumes=self.resume_count,endpoint_holds=self.holds)
        result.setdefault('endpoint_path','pass')
        self.reset()
        return result


class ContinuationGuard(AdaptiveEndpoint):
    """Kiosk 600 ms VAD. Protect a pause without delaying ordinary speech.

    At 520 ms release the buffered silence unless ASR found a dangling
    phrase or the isolated grace trial is still awaiting a verdict.
    The short trial passes 80 ms and restores 40 ms on resumption.
    The model still owns turn boundaries. No forced commit or synthetic audio.
    """
    def __init__(self, lookup=recognize, *, short=False, score=None, margin=False, early=False,
                 grace=False):
        super().__init__(lookup)
        self.short=short
        self.score=score
        # A 1200 ms hesitation is flanked by the quiet edges of real words.
        # Extend only an already confirmed hold, never the probe deadline.
        self.hold_ms=1360 if margin is True and not short and score is None else 1240
        # Start only the private ASR copy earlier. Keep the 140 ms raw prefix
        # and 520 ms release unchanged. Native VAD still owns the final stop.
        self.early = early is True and self.hold_ms==1360
        # Reserve at most three additional 20 ms frames for a pending result.
        # Never extend an error, a ready normal verdict or a native duplex turn.
        self.grace = grace is True and self.early
        self.probe_timeout = .49 if self.grace else .43 if self.early else .36

    async def _score(self,pcm):
        start=time.monotonic()
        try:
            result=await asyncio.wait_for(self.score(pcm),.29)
            prob=float(result['probability'])
            elapsed=float(result['compute_ms'])
            if 0<=prob<=1 and 0<=elapsed<300:
                return dict(smart_probability=round(prob,4),smart_compute_ms=round(elapsed,2),
                            smart_roundtrip_ms=round(1000*(time.monotonic()-start),2))
        except Exception:
            pass
        return dict(smart_unavailable=True)

    def _cancel_score(self):
        if getattr(self,'score_task',None):
            self.score_task.cancel()
        self.score_task=None

    def reset(self):
        self._cancel_score()
        super().reset()
        self.resumed_bytes=0
        self.probes=self.expired=self.late_resumes=self.cancelled=0
        self.probe_peak=self.confirmed_peak=0
        self.unfinished=self.timed_out=self.failed=self.pending_peak=0
        self.probe_at=None
        self.in_grace=False
        self.grace_entries=self.grace_resumes=self.grace_peak=0
        self.grace_normal=self.grace_holds=self.grace_other=0

    def stopped(self):
        # A delayed server stop can refer to the *previous* clause. Keep
        # only the new onset in the private ASR copy, never replay PCM.
        carry=self.tail[-self.resumed_bytes:] if self.resumed_bytes and not self.done and not self.pause else b''
        # Resumption clears the last decision. Preserve only counters for
        # diagnosing an earlier clause of this utterance before reset().
        diagnostics={}
        if self.hold_ms==1360:
            diagnostics=dict(endpoint_probes=self.probes,endpoint_expired=self.expired,
                    endpoint_cancelled=self.cancelled,endpoint_late_resumes=self.late_resumes,
                    endpoint_unfinished=self.unfinished,endpoint_timed_out=self.timed_out,
                    endpoint_failed=self.failed,endpoint_pending_peak_ms=self.pending_peak,
                    endpoint_probe_start_ms=80 if self.early else 160,
                    endpoint_probe_peak_ms=self.probe_peak,endpoint_hold_peak_ms=self.confirmed_peak)
        if self.grace:
            diagnostics.update(endpoint_grace_entries=self.grace_entries,
                    endpoint_grace_resumes=self.grace_resumes,endpoint_grace_peak_ms=self.grace_peak,
                    endpoint_grace_normal=self.grace_normal,endpoint_grace_holds=self.grace_holds,
                    endpoint_grace_other=self.grace_other,endpoint_grace_pending=int(self.in_grace))
        result=super().stopped()
        result.update(diagnostics)
        if carry:
            self.tail.extend(carry)
            self.voice=sum(20 for i in range(0,len(carry),640) if audioop.rms(carry[i:i+640],2)>=200)
        return result

    def feed(self, raw, speaking):
        if len(raw) not in (640,1280,2560,3200):
            packet=bytes(self.held)+raw
            self.reset()
            return packet
        return b''.join(self._frame(raw[i:i+640],speaking) for i in range(0,len(raw),640))

    def _frame(self, raw, speaking):
        self.tail.extend(raw)
        del self.tail[:-32*(8000 if self.score else 2400)]
        if self.resumed_bytes:
            self.resumed_bytes=min(len(self.tail),self.resumed_bytes+len(raw))
        if audioop.rms(raw,2)>=200:
            self._cancel_score()
            if self.in_grace:
                self.grace_resumes+=1
                self.in_grace=False
            self.voice+=20
            if self.task:
                if not self.task.done() and not self.done:
                    self.cancelled+=1
                self.task.cancel()
                self.task=None
            if self.held or self.done:
                self.resume_count+=1
                if self.done:
                    self.late_resumes+=1
                self.resumed_bytes=len(raw)
            packet=bytes(self.held[-(40 if self.short else 80)*32:])+raw
            self.held.clear()
            self.pause=0
            self.done=False
            self.decision={}
            return packet
        if not self.voice:
            # Keep only a short pre-roll in the private ASR copy. Long idle
            # periods must not turn every short query into six seconds of ASR.
            del self.tail[:-32*160]
        if self.done or not speaking or self.voice<240:return raw
        self.pause+=20
        passthrough=80 if self.short else 140
        if self.pause < (80 if self.early else passthrough+20):return raw
        if self.task is None:
            self.probes+=1
            probe=bytes(self.tail[-32*2400:])
            self.probe_ms=len(probe)//32
            if self.hold_ms==1360:self.probe_at=time.monotonic()
            self.task=asyncio.create_task(self._probe(probe))
            if self.score:
                self.score_task=asyncio.create_task(self._score(bytes(self.tail)))
        if self.pause<=passthrough:return raw
        self.held.extend(raw)
        stats={}
        if self.score_task and self.score_task.done() and not self.score_task.cancelled():
            stats=self.score_task.result()
        earliest=320 if self.score else 400
        confident=not self.score or stats.get('smart_probability',0)>=.85
        if self.short and self.pause>=earliest and confident and not self.decision and self.task.done() and not self.task.cancelled():
            verdict,cost=self.task.result()
            if verdict=='complete':
                self.decision=dict(endpoint_path=verdict,endpoint_asr_ms=cost,endpoint_input_ms=self.probe_ms,**stats)
        if self.pause<520 and not self.decision:return b''
        if not self.decision:
            if self.grace and self.pause<580 and not self.task.done():
                if not self.in_grace:
                    self.grace_entries+=1
                    self.in_grace=True
                self.grace_peak=max(self.grace_peak,self.pause+20-520)
                return b''
            verdict,cost='fallback',None
            if self.task.done() and not self.task.cancelled():
                verdict,cost=self.task.result()
            else:
                self.task.cancel()
            if cost is None or verdict=='timeout':self.expired+=1
            if self.hold_ms==1360:
                if cost is None:
                    self.unfinished+=1
                    self.pending_peak=max(self.pending_peak,round(1000*(time.monotonic()-self.probe_at)))
                elif verdict=='timeout':self.timed_out+=1
                elif verdict=='fallback':self.failed+=1
            if self.in_grace:
                self.in_grace=False
                if verdict=='hold':self.grace_holds+=1
                elif verdict=='normal':self.grace_normal+=1
                else:self.grace_other+=1
            if cost is not None:
                self.probe_peak=max(self.probe_peak,cost)
                if verdict=='hold':self.confirmed_peak=max(self.confirmed_peak,cost)
            if self.score and not stats:stats=dict(smart_unavailable=True)
            if verdict=='complete' and not confident:verdict='normal'
            self.decision=dict(endpoint_path='fallback' if verdict=='timeout' else verdict,
                               endpoint_timeout=verdict=='timeout',endpoint_asr_ms=cost,endpoint_input_ms=self.probe_ms,**stats)
            if verdict=='hold':self.holds+=1
        if self.decision['endpoint_path']=='hold' and self.pause<self.hold_ms:return b''
        if self.short and self.decision['endpoint_path']!='complete' and self.pause<600:return b''
        self.decision['endpoint_release_ms']=self.pause
        self.done=True
        packet=bytes(self.held)
        self.held.clear()
        return packet
