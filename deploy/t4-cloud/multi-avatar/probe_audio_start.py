"""Direct audio onset experiment with only synthetic fixtures. Run in an idle candidate."""
import asyncio
import base64
from pathlib import Path
import sys
import time

import numpy as np

ROOT = Path('/formal')
clock = time.monotonic


async def trial(conn, audio, size, manual):
    await conn.connect()
    started = clock()
    tail = started+len(audio)/32000

    async def collect():
        first = stop = created = None
        pcm = bytearray()
        while True:
            e = await conn.receive()
            at = round(1000*(clock()-tail))
            if e['type']=='input_audio_buffer.speech_stopped':
                stop = at
            if e['type']=='response.created':
                created = at
            if e['type']=='response.audio.delta':
                raw = base64.b64decode(e['delta'])
                if not pcm:
                    first, chunk = at, len(raw)//48
                pcm.extend(raw)
                peak = np.abs(np.frombuffer(pcm,'<i2').astype(np.int32))
                if np.any(peak>500) or len(pcm)>24000:
                    def onset(level):
                        idx = np.flatnonzero(peak>level)
                        return int(idx[0]//24) if idx.size else None
                    return stop,created,first,chunk,onset(16),onset(500)
            if e['type']=='response.done':
                raise RuntimeError('No audible data')

    task = asyncio.create_task(collect())
    try:
        for n in range(0,len(audio)+64000,size):
            await asyncio.sleep(max(0,started+(n+size)/32000-clock()))
            if task.done():
                break
            part = audio[n:n+size].ljust(size,b'\0')
            await conn.send('input_audio_buffer.append',audio=base64.b64encode(part).decode())
            if manual and n+size>=len(audio)+200*32:
                await conn.send('input_audio_buffer.commit')
                await conn.send('response.create')
                break
        return await asyncio.wait_for(task,8)
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)


async def main():
    if not (ROOT/'verified.json').is_file() or (ROOT/'activated.json').exists():
        raise RuntimeError('Use only a verified, unactivated candidate')
    sys.path[:0] = [str(ROOT/'avatar-2d/experiments/qwen-realtime-v2'),str(ROOT)]
    from provider import QwenConnection
    import compare_realtime as reference
    reference.HERE = Path(__file__).resolve().parent
    clips = [reference.fixture(i) for i in range(5)]
    for run,modes in enumerate((('normal','manual_200'),('normal','packet20','brief')),1):
        for i,clip in enumerate(clips):
            for mode in (modes if i%2==0 else reversed(modes)):
                conn = QwenConnection(model=reference.FLASH,vad_silence_ms=600,
                    instructions='用中文直接作答，限十五字。' if mode=='brief'
                    else '你是合成语音测试助手，请直接用一句简短中文回答，最多十五个字。')
                if mode=='manual_200':
                    conn.turn_detection_spec = lambda:None
                try:
                    result = await trial(conn,clip,640 if mode=='packet20' else 1280,mode=='manual_200')
                    print(run,mode,i,*result,sep=',',flush=True)
                except Exception as exc:
                    print('FAIL',run,mode,i,type(exc).__name__,flush=True)
                finally:
                    await conn.close()


if __name__=='__main__':
    asyncio.run(main())
