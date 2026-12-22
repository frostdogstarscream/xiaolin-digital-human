"""Synthetic wake-ASR overlap and endpoint replay. Only for isolated validation."""
import asyncio
from pathlib import Path
import re
import sys
import time

ROOT = Path('/formal')
clock = time.monotonic


def decision(text, wait):
    """Conservative ablation, not a general end-of-utterance classifier."""
    words = re.sub(r'[\s，。！？,.?!、]+$', '', text.strip())
    unfinished = (not words or re.search(r'(然后|还有|但是|以及|因为|如果|帮我|请问|这个|关于|比如|想要|的|和|把|给|跟)$', words)
                  or (words.startswith(('如果','假如','要是','因为')) and not re.search(r'[，,]', words)))
    directive = re.search(r'(请|只需|只要|只说|只回答|麻烦|帮我|告诉我|给我)', words)
    # Even a grammatically complete question can be followed by instructions.
    if unfinished or not directive:
        return 1100
    return min(1100, max(320, 160 + wait))


async def transcribe(http, pcm):
    from wake_gate import wav_bytes
    start = clock()
    async with http.post('http://127.0.0.1:8780/transcribe',data=wav_bytes(pcm),
                         headers={'X-Avatar-ASR':'1','Content-Type':'audio/wav'},timeout=4) as r:
        r.raise_for_status()
        text = (await r.json()).get('text','').strip()
    return text, round((clock()-start)*1000)


async def replay(http, fixture):
    import numpy as np
    for raw in (False, True):
        for q in range(5):
            audio = fixture(q, raw)
            frames = np.frombuffer(audio, '<i2').astype(float).reshape(-1,320)
            active = np.flatnonzero(np.sqrt((frames**2).mean(1)) > 328)
            busy = 0
            for i,j in zip(active, list(active[1:])+[active[-1]+101]):
                gap = int(j-i-1)*20
                at = int(i+1)*20
                if gap < 160:
                    continue
                if at+160 < busy:
                    ms, endpoint = -1, 1100
                else:
                    text,ms = await transcribe(http,audio[:at*32])
                    busy = at+160+ms
                    endpoint = decision(text,ms)
                print('GATE',int(raw),q,at,gap if j<=active[-1] else -1,ms,endpoint,flush=True)
                if endpoint <= gap:
                    break


async def wake(http, audio, group):
    from provider import QwenConnection
    c = QwenConnection(instructions='你是合成语音测试助手，请直接用一句简短中文回答，最多十五个字。',vad_silence_ms=600)
    link = QwenConnection()
    start = clock()
    task = asyncio.create_task(link.open_link()) if group=='B' else None
    try:
        text,ms = await transcribe(http,audio)
        assert text
        used = bool(task and task.done() and not task.cancelled() and task.exception() is None and c.take_link(link))
        await c.connect()
        ready = round((clock()-start)*1000)
        await c.send('conversation.item.create',item=dict(type='message',role='user',
                     content=[dict(type='input_text',text=text)]))
        await c.send('response.create')
        while True:
            event = await c.receive()
            if event['type']=='response.audio.delta':
                return ms, int(used), ready, round((event['_frame_at']-start)*1000)
            if event['type']=='response.done':
                raise RuntimeError('Missing PCM')
    finally:
        if task:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        await asyncio.gather(c.close(),link.close())


async def direct(reference):
    """Three paired blocks of five turns. Measure the receive protocol timestamp."""
    import base64
    from provider import QwenConnection
    for run, order in enumerate(('AB','BA','AB')):
        for group in order:
            c = QwenConnection(instructions='你是合成语音测试助手，请直接用一句简短中文回答，最多十五个字。',vad_silence_ms=600)
            c.test_disable_thinking = group == 'B'
            try:
                session = await c.connect()
                if group == 'B' and session.get('enable_thinking') is not False:
                    raise RuntimeError('Candidate does not implement explicit thinking control')
                for j in range(5):
                    q = (run+j)%5
                    clip = reference.fixture(q)
                    stamps = {}
                    start = clock()
                    tail = start+len(clip)/32000

                    async def listen():
                        while True:
                            event = await c.receive()
                            stamps.setdefault(event['type'],round((event['_frame_at']-tail)*1000))
                            if event['type']=='response.done':
                                return

                    task = asyncio.create_task(listen())
                    try:
                        for i in range(0,len(clip)+64000,1280):
                            await asyncio.sleep(max(0,start+(i+1280)/32000-clock()))
                            if task.done() or 'input_audio_buffer.speech_stopped' in stamps:
                                break
                            chunk = clip[i:i+1280].ljust(1280,b'\0')
                            await c.send('input_audio_buffer.append',audio=base64.b64encode(chunk).decode())
                        await asyncio.wait_for(task,10)
                    finally:
                        task.cancel()
                        await asyncio.gather(task,return_exceptions=True)
                    keys = ('input_audio_buffer.speech_stopped','response.created','response.audio.delta','response.done')
                    print('CALL',group,run,j,q,*(stamps[k] for k in keys),flush=True)
                    await asyncio.sleep(.5)
            finally:
                await c.close()


async def main():
    if not (ROOT/'verified.json').is_file() or (ROOT/'activated.json').exists() or (ROOT/'.validating').exists():
        raise RuntimeError('Expected an idle verified candidate')
    sys.path[:0] = [str(ROOT/'avatar-2d/experiments/qwen-realtime-v2'),str(ROOT)]
    import aiohttp
    import compare_realtime as reference
    reference.HERE = Path(__file__).resolve().parent
    if sys.argv[1:]==['--direct']:
        return await direct(reference)
    async with aiohttp.ClientSession(trust_env=False) as http:
        await replay(http,reference.fixture)
        for batch in range(2):
            for i in range(5):
                q = (i+batch)%5
                for mode in ('AB' if (q+batch)%2==0 else 'BA'):
                    try:
                        metrics = await asyncio.wait_for(wake(http,reference.fixture(q),mode),12)
                        print('CALL',batch,mode,q,*metrics,flush=True)
                    except Exception as exc:
                        print('FAIL',batch,mode,q,type(exc).__name__,flush=True)


if __name__=='__main__':
    asyncio.run(main())
