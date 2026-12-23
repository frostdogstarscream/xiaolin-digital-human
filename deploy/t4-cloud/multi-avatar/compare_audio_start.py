"""Matched pre-cutover tests. Run only inside a verified, isolated Xiaolin candidate."""
import argparse
import asyncio
from collections import deque
import hashlib
import json
from pathlib import Path
import time

import compare_realtime as reference
import validate_multi_avatar_release as validation

HERE = Path(__file__).resolve().parent
clock = time.monotonic
FLASH = reference.FLASH
# Reverse paired orders, rotate questions. T isolates the leading quiet samples.
PLAN = ('AFMT', 'TMFA', 'MAF', 'FAM')
MODES = {'A':'base','T':'trim','F':'fast','M':'fast','N':'fast','S':'fast','R':'fast','P':'fast','H':'fast','U':'fast','V':'fast'}
QUESTIONS = 5
RATES = []


def observe_feedback():
    # Process-local diagnostic for a fresh validation receiver. Never modify feedback.
    from aiortc.rtcrtpreceiver import RTCRtpReceiver
    from aiortc.rtp import unpack_remb_fci
    original = RTCRtpReceiver._send_rtcp

    async def measured(receiver, packet):
        if getattr(packet,'fci',b'').startswith(b'REMB'):
            bitrate,_ = unpack_remb_fci(packet.fci)
            RATES.append((clock(),bitrate))
        return await original(receiver,packet)
    RTCRtpReceiver._send_rtcp=measured


def tap_audio(pc):
    # Observation only. No changes to decoder, clock, RTP packets or prefetch.
    receiver = next(t.receiver for t in pc.getTransceivers() if t.kind == 'audio')
    jitter = receiver._RTCRtpReceiver__jitter_buffer
    add = jitter.add
    pending = {}
    released = deque(maxlen=300)

    def observe(packet):
        now = clock()
        pending[packet.timestamp] = now
        outcome = add(packet)
        encoded = outcome[1]
        if encoded is not None:
            arrival = pending.pop(encoded.timestamp, None)
            if arrival is not None:
                # aiortc maps this object's timestamp to the decoded PTS after add().
                released.append((encoded, arrival, clock()))
        if len(pending)>64:
            pending.pop(next(iter(pending)))
        return outcome

    jitter.add = observe

    def lookup(pts):
        return next((pair[1:] for pair in reversed(released)
                     if pair[0].timestamp == round(pts*48000)), None)
    return lookup


async def compare(url, http, sid, ws, events, wait_event, health, pc, frames, voiced_at, media):
    reference.HERE = HERE
    clips = [reference.fixture(i) for i in range(5)]
    natural = [reference.fixture(i,raw=True) for i in range(5)]
    start = clock()
    state = await health()
    assert state['model']==FLASH and state['settings']['vad_silence_ms']==600
    assert state['render_stats']['lookahead_frames']==5
    arrivals = tap_audio(pc)
    results = []
    async def connect(group):
        mark = len(events)
        await ws.send_json({'type':'stop'})
        await wait_event('provider_stopped',mark,8)
        mark = len(events)
        await ws.send_json({'type':'validation_connect','vad_ms':600,'timing_mode':MODES[group],
                            'disable_thinking':group=='N','adaptive_endpoint':group in ('S','P','H','V')})
        ready = await wait_event('provider_ready',mark,15)
        assert ready['model']==FLASH

    async def trial(row, clip):
        await asyncio.sleep(.85)
        gaps_before=(await health())['render_stats']['speech_gaps']
        mark = len(events)
        before = len(voiced_at)
        t = clock()
        tail = t+len(clip)/32000
        data = clip+bytes(32000*3)
        size = 640 if row['group'] in ('M','H') else 1280
        for i in range(0,len(data),size):
            await asyncio.sleep(max(0,t+(i+size)/32000-clock()))
            block=data[i:i+size].ljust(size,b'\0')
            if block:
                await ws.send_bytes(block)
            if any(e['type']=='speech_stopped' for e in events[mark:]):
                break
        await wait_event('speech_stopped',mark,8)
        play = await wait_event('playing',mark,10)
        await wait_event('playback_done',mark,25)
        await wait_event('response_done',mark,8)
        await asyncio.sleep(.20)
        info = play['timing']
        assert info['validation'] and not info['tool_used'] and info['source']=='voice'
        assert info['model']==FLASH and info['vad_ms']==600 and info['mode']==MODES[row['group']]
        if row['group'] in ('S','P','R') or 'adaptive_endpoint' in info:
            assert info['adaptive_endpoint']==(row['group'] in ('S','P','H','V'))
            row.update({k:info.get(k) for k in ('endpoint_path','endpoint_wait_ms','endpoint_asr_ms','endpoint_resumes','endpoint_holds')})
        assert pc.connectionState=='connected' and len(voiced_at)>before
        assert sum(e['type']=='playing' for e in events[mark:])==1
        sound=voiced_at[before]
        audio_at,pts=min(media['audio'],key=lambda a:abs(a[0]-sound))
        assert abs(sound-audio_at)<.015
        packet = arrivals(pts)
        played=info['track_mono']
        row.update(status='early' if i+size<len(clip) or sound<tail else 'ok',
                   rtc=round((sound-tail)*1000),stop=round((info['stop_mono']-tail)*1000),
                   pcm=round((info['pcm_mono']-tail)*1000),generate=info['stop_to_pcm_ms'],
                   play=round(1000*(played-info['pcm_mono'])),post=round(1000*(sound-played)),
                   lead=info['lead_ms'],trim=info['trim_ms'],advanced=info['initial_frames'],
                   chunk=info['first_chunk_ms'],created=info['stop_to_created_ms'])
        if packet is not None:
            arrived, released=packet
            row.update(to_rtp=round(1000*(arrived-played),1),jitter=round(1000*(released-arrived),1),
                       decode=round(1000*(sound-released),1))
        row['speech_gaps']=(await health())['render_stats']['speech_gaps']-gaps_before
        row['parts']={k:info[k] for k in ('pcm_pack_ms','input_wait_ms','lookahead_ms',
                      'infer_batch_ms','compose_push_ms','rtc_queue_ms')}
        row['media']=reference.media_metrics(media,t)
        row['worst']=round(row['media']['video']['worst_ms'])
        if row['worst']>80:
            v=[at for at,_ in media['video'] if at>=t]
            row['gaps']=[(round((a-tail)*1000),round((b-a)*1000)) for a,b in zip(v,v[1:]) if b-a>.08]
            print('GAPS',row['gaps'],flush=True)

    try:
        for batch,groups in enumerate(PLAN):
            for group in groups:
                await connect(group)
                for pos in range(QUESTIONS):
                    q=(pos+batch)%5
                    clip=(natural if group in ('R','P') else clips)[q]
                    if group in ('U','V'):
                        reference.HERE=Path('/formal/validation-logs/endpoint/extra')
                        try:
                            clip=reference.fixture(2*q)+bytes(840*32)+reference.fixture(2*q+1)
                        finally:
                            reference.HERE=HERE
                    row=dict(batch=batch+1,group=group,q=q,clip_sha256=hashlib.sha256(clip).hexdigest())
                    try:
                        await trial(row,clip)
                    except Exception as exc:
                        row['status']=type(exc).__name__
                        import traceback
                        traceback.print_exc(limit=2)
                        if sum(x['status'] not in ('ok','early') for x in results)>=2:raise
                        await connect(group)
                    results.append(row)
                    if group in ('S','P','H','V'):
                        print('DECISION',batch+1,group,q,*[row.get(k) for k in
                             ('endpoint_path','endpoint_wait_ms','endpoint_asr_ms','endpoint_resumes')],flush=True)
                    with (HERE/'results.jsonl').open('a') as f:
                        f.write(json.dumps(row)+'\n')
                    print('AB',*[row.get(k,'-') for k in ('batch','group','q','status','rtc','stop','pcm',
                          'play','lead','trim','advanced','to_rtp','jitter','decode','worst')],flush=True)
    finally:
        await ws.send_json({'type':'stop'})
    h=await health()
    assert h['model']==FLASH and h['settings']['vad_silence_ms']==600 and not h['render_error']
    summary=reference.media_metrics(media,start)
    if RATES:
        v=[at for at,_ in media['video']]
        summary['feedback']=[(round((at-v[0])*1000),rate) for at,rate in RATES]
        summary['video_gaps']=[(round((a-v[0])*1000),round(1000*(b-a)))
                               for a,b in zip(v,v[1:]) if b-a>.08]
        print('RATE',len(RATES),[int(b/1000) for _,b in RATES[:7]],int(RATES[-1][1]/1000),flush=True)
        print('GAPS',summary['video_gaps'],flush=True)
    stats=h['render_stats']
    for k in ('lookahead_frames','alignment_checks','alignment_errors','speech_gaps','speech_frames',
              'render_warmup_ms','mel_max_ms','infer_max_ms','compose_max_ms','push_max_ms'):
        summary[k]=stats.get(k)
    (HERE/'media.json').write_text(json.dumps(summary))
    print('SYNC',stats['alignment_checks'],stats['alignment_errors'],stats['speech_gaps'],flush=True)
    print('WARMUP',*[summary[k] for k in ('render_warmup_ms','mel_max_ms','infer_max_ms',
                                          'compose_max_ms','push_max_ms')],flush=True)
    for k in ('video','audio'):
        s=summary[k]
        print('STREAM',k,s['count'],s['fps'],s['p99_ms'],s['worst_ms'],s['over80'],s['pts_errors'],flush=True)
    assert stats['alignment_checks']>0 and stats['alignment_errors']==0
    print('COMPARED',len(results),h['model'],flush=True)


if __name__=='__main__':
    assert not Path('/formal/activated.json').exists() and Path('/formal/.validating').is_file()
    assert not (HERE/'results.jsonl').exists()
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--group',choices=list(MODES),help='Run a single group on a fresh connection')
    parser.add_argument('--thinking-pairs',action='store_true',
                        help='Alternate F (default) vs N (explicit thinking off) on identical clips')
    parser.add_argument('--protect-pairs',action='store_true',help='Repeat 840ms pauses and ordinary questions at 40ms')
    parser.add_argument('--cadence-pairs',action='store_true',help='Compare F 40ms, M 20ms and H 20ms with continuation guard')
    parser.add_argument('--endpoint-pairs',action='store_true',
                        help='Alternate F (600 ms) and S (adaptive), then raw clips R and P')
    parser.add_argument('--first-only',action='store_true')
    parser.add_argument('--record-remb',action='store_true')
    args=parser.parse_args()
    if args.thinking_pairs:
        if args.group:parser.error('--thinking-pairs conflicts with --group')
        PLAN=('FN','NF','NF','FN')
    if args.endpoint_pairs:
        if args.group or args.thinking_pairs:parser.error('Incompatible endpoint comparison')
        PLAN=('FS','SF','SF','FS','RP')
    if args.cadence_pairs:
        if args.group or args.endpoint_pairs or args.thinking_pairs:parser.error('Incompatible cadence comparison')
        PLAN=('FMH','HMF','RP','UV')
    if args.protect_pairs:
        if args.group or args.thinking_pairs or args.endpoint_pairs or args.cadence_pairs:
            parser.error('Incompatible protection comparison')
        PLAN=('UV','VU','FS','SF')
    if args.group:PLAN=(args.group,)
    if args.first_only:
        if not args.group:parser.error('--first-only requires --group')
        QUESTIONS=1
    if args.record_remb:observe_feedback()
    asyncio.run(validation.main(comparison=compare))
