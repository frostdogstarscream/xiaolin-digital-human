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


async def recognize(pcm):
    rx, tx = await asyncio.open_unix_connection(SOCKET)
    try:
        tx.write(struct.pack('!I',len(pcm))+pcm)
        await tx.drain()
        answer = await rx.readexactly(1)
        return {b'H':'hold', b'N':'normal'}.get(answer,'fallback')
    finally:
        tx.close()


class AdaptiveEndpoint:
    """One per test session. The model owns the normal 600 ms boundary."""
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
            verdict = await asyncio.wait_for(self.lookup(pcm),.32)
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
