"""Qwen transport-only probe. Uses synthetic wav files on an inactive candidate."""
import asyncio
import audioop
import base64
import hashlib
import sys
import time
from pathlib import Path

ROOT = Path('/formal')
clock = time.monotonic


async def trial(c, clip, packet_ms):
    stamps = {}
    start = clock()
    tail = start+len(clip)/32000
    size = packet_ms*32
    writes = []
    responses = []
    async def receive():
        item_id = None
        while True:
            e = await c.receive()
            kind = e['type']
            if kind == 'input_audio_buffer.speech_started':
                item_id = e.get('item_id')
            if kind == 'conversation.item.input_audio_transcription.completed' and (
                    not item_id or e.get('item_id') != item_id):
                continue
            at = e.get('_frame_at',clock())
            stamps.setdefault(kind,at)
            if kind == 'response.created':
                responses.append(at)
            if kind == 'response.audio.delta' and 'voiced' not in stamps:
                raw = base64.b64decode(e['delta'])
                if audioop.max(raw,2)>500:
                    stamps['voiced'] = at
            if kind == 'response.done':
                if e['response'].get('status') != 'completed':
                    raise RuntimeError('Incomplete response')
                return
    task = asyncio.create_task(receive())
    try:
        for i in range(0,len(clip)+64000,size):
            due = start+(i+size)/32000
            await asyncio.sleep(max(0,due-clock()))
            if task.done() or 'input_audio_buffer.speech_stopped' in stamps:
                break
            block = clip[i:i+size].ljust(size,b'\0')
            await c.send('input_audio_buffer.append',audio=base64.b64encode(block).decode())
            writes.append(clock()-due)
        await asyncio.wait_for(task,12)
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
    if len(responses)!=1 or len(writes)*size<len(clip):
        raise RuntimeError('Unexpected turn boundary')
    def delta(*names):
        times=[stamps[k] for k in names if k in stamps]
        return round((min(times)-tail)*1000) if times else '-'
    return (delta('input_audio_buffer.speech_stopped'),delta('response.created'),
            delta('conversation.item.input_audio_transcription.completed'),
            delta('response.audio_transcript.delta','response.text.delta'),
            delta('response.audio.delta'),delta('voiced'),delta('response.done'),
            round(1000*max(writes),1),round(start-c.opened_at,2))


async def main():
    if not (ROOT/'verified.json').is_file() or (ROOT/'activated.json').exists():
        raise RuntimeError('Inactive candidate required')
    sys.path[:0]=[str(ROOT/'avatar-2d/experiments/qwen-realtime-v2'),str(ROOT)]
    import compare_realtime as reference
    from provider import QwenConnection, MODEL
    reference.HERE=Path(__file__).resolve().parent
    assert MODEL=='qwen-audio-3.1-realtime-flash'
    clips=[reference.fixture(q) for q in range(5)]
    for rep in range(3):
        c=QwenConnection(instructions='你是合成语音测试助手，请直接用一句简短中文回答，最多十五个字。',vad_silence_ms=600)
        try:
            session=await c.connect()
            assert session['turn_detection']['silence_duration_ms']==600
            for j in range(15):
                if (ROOT/'activated.json').exists():raise RuntimeError('Activated')
                interval=(20,40,80)[(rep+j)%3]
                q=j%5
                times=await trial(c,clips[q],interval)
                print('SAMPLE',rep,j,interval,q,*times,hashlib.sha256(clips[q]).hexdigest()[:10],flush=True)
                await asyncio.sleep(.35)
        finally:
            await c.close()


if __name__=='__main__':
    asyncio.run(main())
