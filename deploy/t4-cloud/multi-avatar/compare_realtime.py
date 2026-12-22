"""Matched speech benchmark. Run only inside a verified, unactivated Xiaolin candidate."""
import asyncio
import hashlib
import json
import time
import wave
from pathlib import Path

import numpy as np
import validate_multi_avatar_release as validation

FLASH = 'qwen-audio-3.1-realtime-flash'
SEED = 'doubao-seeduplex-3.0'
CONTROL = Path('/formal/.validating').read_bytes() == b'control' if Path('/formal/.validating').is_file() else False
VAD_TEST = Path(__file__).parent.name == 'speed'
HERE = Path('/formal/validation-logs') / ('speed' if VAD_TEST else 'play-control' if CONTROL else 'play-fast')
clock = time.monotonic


def fixture(index, raw=False):
    with wave.open(str(HERE / ('q%d.wav' % index)), 'rb') as f:
        assert (f.getnchannels(), f.getframerate(), f.getsampwidth()) == (1, 16000, 2)
        samples = np.frombuffer(f.readframes(f.getnframes()), '<i2').astype(float)
    samples = np.pad(samples, (0, -len(samples) % 320))
    rms = np.sqrt(np.mean(samples.reshape(-1,320)**2, axis=1))
    active = rms > 328
    gain = min(27500 / np.max(abs(samples)), 1600 / np.sqrt(np.mean(rms[active]**2)))
    samples = (samples * gain).astype('<i2')
    voice = np.flatnonzero(rms * gain > 328)
    start = max(0, int(voice[0])-5)
    end = int(voice[-1])+1
    # Keep at most 120 ms of each long internal pause. Use the same bytes for both engines.
    keep = np.ones(len(rms),dtype=bool)
    for left,right in zip(voice,voice[1:]):
        if not raw and right-left > 7:
            keep[left+4:right-3] = False
    return samples.reshape(-1,320)[start:end][keep[start:end]].tobytes()


def media_metrics(media, start):
    result = {}
    for kind in ('video', 'audio'):
        points = np.array([(at, pts) for at,pts in media[kind] if at >= start])
        gaps = np.diff(points[:,0])*1000
        steps = np.diff(points[:,1])*1000
        result[kind] = dict(count=len(points),fps=round(1000/gaps.mean(),3),
                            p95_ms=round(float(np.percentile(gaps,95)),2),
                            p99_ms=round(float(np.percentile(gaps,99)),2),
                            worst_ms=round(float(gaps.max()),2),over80=int(sum(gaps>80)),
                            pts_errors=int(sum(np.abs(steps-20)>.2)),
                            clock_error_ms=round(float(sum(steps-gaps)),2))
    return result


async def compare(url, http, sid, ws, events, wait_event, health, pc, frames, voiced_at, media):
    clips = [fixture(i) for i in range(5)]
    rows = []
    started = clock()
    initial = await health()
    assert initial['model'] == FLASH and initial['seeduplex_available']
    assert initial['settings']['vad_silence_ms'] == 600
    assert initial['render_stats']['lookahead_frames'] == (10 if CONTROL else 5)

    async def select(model):
        t = clock()
        async with http.patch(url+'/api/settings', headers={'X-Demo-Session':sid},
                              json={'model':model}) as response:
            assert response.status == 200 and (await response.json())['model'] == model
        h = await health()
        assert h['model'] == model and h['rtc_connected'] and not h['provider_connected']
        return round(1000*(clock()-t))

    async def connect(model, vad=None):
        mark = len(events)
        t = clock()
        await ws.send_json({'type':'validation_connect', 'vad_ms':vad})
        ready = await wait_event('provider_ready',mark,15)
        assert ready['model'] == model
        return round((clock()-t)*1000)

    async def trial(row, clip):
        await asyncio.sleep(.85)
        mark = len(events)
        before = len(voiced_at)
        t = clock()
        tail = t+len(clip)/32000
        data = clip+bytes(32000*3)
        for i in range(0,len(data),1280):
            await asyncio.sleep(max(0,t+(i+1280)/32000-clock()))
            await ws.send_bytes(data[i:i+1280].ljust(1280,b'\0'))
            if any(e['type']=='speech_stopped' for e in events[mark:]):
                break
        await wait_event('speech_stopped',mark,8)
        row['unsent_ms']=max(0,round(1000*(len(clip)-i-1280)/32000))
        row['tail_stop_ms']=round((clock()-tail)*1000)
        play = await wait_event('playing',mark,10)
        await wait_event('playback_done',mark,25)
        await wait_event('response_done',mark,8)
        await asyncio.sleep(.20)
        timing=play['timing']
        assert timing['validation'] and not timing['tool_used'] and timing['source']=='voice'
        assert timing['model']==row['model'] and pc.connectionState=='connected'
        row['responses']=sum(e['type']=='playing' for e in events[mark:])
        assert len(voiced_at)>before and row['responses']==1
        row['rtc_ms']=round(1000*(voiced_at[before]-tail))
        row['early']=row['rtc_ms']<=0 or row['unsent_ms']>0
        if VAD_TEST:assert timing['vad_ms']==row['vad']
        row['play_ms']=round(play['pcm_to_play_ms'])
        row['stop_pcm_ms']=timing['stop_to_pcm_ms']
        row['stop_signal_ms']=timing['stop_to_created_ms']
        row['signal_pcm_ms']=timing['created_to_pcm_ms']
        for k in ('pcm_pack_ms','input_wait_ms','lookahead_ms','infer_batch_ms','compose_push_ms','rtc_queue_ms'):
            row[k]=timing[k]
        row['media']=media_metrics(media,t)
        row['status']='early' if row['early'] else 'ok'

    try:
        # Rotate the question order and reverse preset order for matched batches.
        plan=[(False,(600,300,400,500)),(False,(500,400,300,600)),
              (False,(300,600)),(False,(600,300)),(True,(300,600,1300))]
        if not VAD_TEST:
            plan=[(False, (None,None)) for _ in range(2 if CONTROL else 4)]
        for batch,(raw,presets) in enumerate(plan):
            if raw:clips=[fixture(i,raw=True) for i in range(5)]
            for slot,vad in enumerate(presets):
                model=FLASH if VAD_TEST or slot==batch%2 else SEED
                # Reconnect even at an AB/BA boundary to equalize history length.
                if (await health())['model']==model:
                    mark=len(events)
                    await ws.send_json({'type':'stop'})
                    await wait_event('provider_stopped',mark,8)
                switch=None if VAD_TEST else await select(model)
                connection=await connect(model,vad)
                for i in range(5):
                    q=(i+batch)%5
                    row=dict(batch=batch+1, position=i+1, question=q, model=model,vad=vad,raw=raw,
                             switch_ms=switch if i==0 else None, ready_ms=connection if i==0 else None,
                             clip_sha256=hashlib.sha256(clips[q]).hexdigest(),status='failed')
                    try:
                        await trial(row,clips[q])
                    except Exception as exc:
                        row['status']=type(exc).__name__
                        row['reconnected']=True
                        mark=len(events)
                        await ws.send_json({'type':'stop'})
                        await wait_event('provider_stopped',mark,8)
                        await connect(model,vad)
                    rows.append(row)
                    with (HERE/'results.jsonl').open('a') as f:
                        f.write(json.dumps(row)+'\n')
                    if VAD_TEST:
                        video=row.get('media',{}).get('video',{})
                        print('AB',batch+1,vad,q,row['status'],row.get('rtc_ms'),row.get('tail_stop_ms'),
                              row.get('stop_pcm_ms'),row.get('play_ms'),row.get('unsent_ms'),
                              video.get('worst_ms'),video.get('over80'),flush=True)
                    else:
                        print('AB',batch+1,'Q' if model==FLASH else 'D',q,row['status'],
                              row.get('rtc_ms'),row.get('stop_pcm_ms'),row.get('play_ms'),flush=True)
    finally:
        if (await health())['model'] != FLASH:
            await select(FLASH)
        await ws.send_json({'type':'stop'})
    h=await health()
    assert h['model']==FLASH and not h['render_error'] and pc.connectionState=='connected'
    if VAD_TEST:assert h['settings']['vad_silence_ms']==600
    video=[t for t in frames if t>=started]
    stats=h['render_stats']
    summary=media_metrics(media,started)
    summary['warmup_ms']=stats.get('render_warmup_ms')
    print('WARMUP',summary['warmup_ms'],flush=True)
    for k in ('lookahead_frames','alignment_checks','alignment_errors','speech_gaps','speech_frames'):
        summary[k]=stats[k]
    (HERE/'media.json').write_text(json.dumps(summary))
    print('SYNC',stats['alignment_checks'],stats['alignment_errors'],stats['speech_gaps'],flush=True)
    for k in ('video','audio'):
        s=summary[k]
        print('STREAM',k,s['fps'],s['p99_ms'],s['worst_ms'],s['over80'],s['pts_errors'],flush=True)
    assert stats['alignment_checks']>0 and stats['alignment_errors']==0
    print('COMPARED',len(rows),len(video),round((len(video)-1)/(video[-1]-video[0]),2),h['model'],flush=True)


if __name__=='__main__':
    assert not Path('/formal/activated.json').exists() and Path('/formal/.validating').is_file()
    assert not (HERE/'results.jsonl').exists()
    asyncio.run(validation.main(comparison=compare))
