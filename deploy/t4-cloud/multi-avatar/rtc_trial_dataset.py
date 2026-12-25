"""Sanitize isolated Flash trial results for the offline report and comparison.

Call with a list of independently assigned slots (CSV), never infer a block from
file order after a failed attempt. The caller keeps the original attempt log.
"""
import csv
import gzip
import json
import math
import re
import statistics
import subprocess
from pathlib import Path

from rtc_trial_link import LINK_MODES
from rtc_trial_trace import frame_rows, incidents, media_delta, network_summary
from rtc_trial_voice import export_voice
from rtc_pressure_summary import add_pressure


def wake_verdict(sample, tail):
    # Use one definition for on-time, late and incomplete observations.
    script = ("const {wakeVerdict}=require('./rtc_trial_browser.cjs');"
              "process.stdout.write(wakeVerdict(...JSON.parse(require('fs').readFileSync(0,'utf8'))))")
    return subprocess.check_output(['node', '-e', script], cwd=Path(__file__).parent,
        input=json.dumps([sample, tail], allow_nan=False).encode(), timeout=10).decode()


def sequence(values, *names):
    return {k: values[k] for k in names if type(values.get(k)) in (int, float, bool)}


def receiver_meter_matches(attempt, slot, observed):
    """Only the named validation meter and the pre-registered arm may run."""
    flags = {"playout_meter": "wake_delivery", "rate_meter": "rate_exposure"}
    meter = slot.get("meter")
    feature = flags.get(meter)
    mode = {"A": "control", "B": "instrument"}.get(slot.get("arm"))
    stats = attempt.get("stats") or {}
    if (not mode or not feature or slot.get("feature") != feature
            or slot.get("config") != "b4slice" or attempt["variant"] != "b4slice"
            or slot.get("slice_tcp") != "1" or slot.get("meter_arm") != mode
            or attempt.get("meter_arm") != mode or stats.get("meter_arm") != mode
            or stats.get("meter_active") is not True):
        return False
    excluded = ("repair_budget", "repair_burst", "send_time", "stamp_mode",
                "frame_pairs", "media_clock", "path_proof", "main_kbps")
    if any(k in section for section in (attempt, slot, observed, stats) for k in excluded):
        return False
    return (observed.get(meter) is True
            and observed.get(feature, False) is (mode == "instrument")
            and all(k not in observed and v not in observed for k, v in flags.items() if k != meter))


def matches_plan(attempt, slot):
    if attempt['mode'] != slot['mode'] or attempt.get('build') != slot['build']:
        return False
    if slot['build'] == 'FROZEN_B' or slot['yield_repeats'] == 'manifest':
        return False
    trace = attempt['variant'] in ('b4trace', 'b4both', 'b4diag')
    guard = attempt['variant'] in ('b4yield', 'b4both', 'b4rtt')
    meter = attempt['variant'] in ('b4observe', 'b4rtt')
    timed = attempt['variant']=='b4stats'
    confirmed = attempt['variant']=='b4confirm'
    recovery = timed or confirmed or attempt['variant']=='b4upgrade'
    grace = attempt['variant']=='b4grace'
    rates = attempt['variant']=='b4rates'
    playout = attempt['variant']=='b4playout'
    clock = attempt['variant']=='b4clock'
    main = attempt['variant'] in ('b4compat','b4main')
    slice_tcp = playout or clock or rates or main or recovery or meter or grace or attempt['variant'] in ('b4diag','b4slice','b4fused','b4small','b4pause','b4margin','b4start','b4early','b4align')
    tcp_buffer = {'b4buffer':'hold','b4fused':'hold','b4fixed':'fixed','b4align':'align'}.get(attempt['variant'],'')
    if tcp_buffer=='align' or slot.get('tcp_buffer')=='align':
        if slot.get('tcp_buffer')!=tcp_buffer:
            return False
    observed = attempt.get('result',{}).get('transport',{}) or {}
    receiver = any('meter_arm' in obj for obj in (slot, attempt, attempt.get('stats') or {}))
    if receiver:
        if not receiver_meter_matches(attempt, slot, observed):
            return False
    elif 'wake_delivery' in observed or 'rate_exposure' in observed or 'feature' in slot:
        return False
    if not receiver and (playout or 'playout_meter' in slot or 'playout_meter' in observed):
        if slot.get('playout_meter')!=str(int(playout)):
            return False
        if attempt.get('result') and observed.get('playout_meter',False) is not playout:
            return False
    if clock or 'media_clock' in slot or 'media_clock' in observed:
        if slot.get('media_clock')!=str(int(clock)):
            return False
        if attempt.get('result') and observed.get('media_clock',False) is not clock:
            return False
    sources = (slot, attempt, observed, attempt.get("stats") or {})
    if any("repair_budget" in obj for obj in sources):
        mode = {"A": "observe", "B": "limit"}.get(slot.get("arm"))
        if (attempt["variant"] != "b4slice" or not mode or slot.get("repair_budget") != mode
                or any("repair_burst" in obj for obj in sources)
                or attempt.get("repair_budget") != mode
                or (attempt.get("result") and observed.get("repair_budget") != mode)
                or (attempt.get("stats") and attempt["stats"].get("repair_budget") != mode)):
            return False
    if any("repair_burst" in obj for obj in (slot, attempt, observed, attempt.get("stats") or {})):
        mode = {"A": "observe", "B": "yield"}.get(slot.get("arm"))
        if (attempt["variant"] != "b4slice" or not mode or slot.get("repair_burst") != mode
                or attempt.get("repair_burst") != mode
                or (attempt.get("result") and observed.get("repair_burst") != mode)
                or (attempt.get("stats") and attempt["stats"].get("repair_burst") != mode)):
            return False
    if ('stamp_mode' in slot or 'stamp_mode' in attempt or 'send_time' in observed
            or 'send_time' in (attempt.get('stats') or {})):
        stamp = {'A': 'observe', 'B': 'pace'}.get(slot.get('arm'))
        if (not rates or not stamp or slot.get('stamp_mode') != stamp
                or attempt.get('stamp_mode') != stamp
                or (attempt.get('result') and observed.get('send_time') != stamp)
                or (attempt.get('stats') and attempt['stats'].get('send_time') != stamp)):
            return False
    if not receiver and (rates or 'rate_meter' in slot or 'rate_meter' in observed):
        if slot.get('rate_meter')!=str(int(rates)):
            return False
        if attempt.get('result') and observed.get('rate_meter',False) is not rates:
            return False
    if main or 'main_kbps' in slot or 'main_kbps' in observed:
        expected = 6800 if main else 0
        if slot.get('main_kbps')!=str(expected):
            return False
        if attempt.get('result') and observed.get('main_kbps',0)!=expected:
            return False
    if confirmed or 'standby_release' in slot or 'standby_release' in observed:
        if slot.get('standby_release')!=str(int(confirmed)):
            return False
        if attempt.get('result') and observed.get('standby_release',False) is not confirmed:
            return False
    if timed or 'stats_timeout' in slot or 'stats_timeout' in observed:
        if slot.get('stats_timeout')!=str(int(timed)):
            return False
        if attempt.get('result') and observed.get('stats_timeout',False) is not timed:
            return False
    if recovery or 'relay_recovery' in slot or 'relay_recovery' in observed:
        if slot.get('relay_recovery')!=str(int(recovery)):
            return False
        if attempt.get('result') and observed.get('relay_recovery',False) is not recovery:
            return False
    if meter and slot.get('repair_meter')!='1' or not meter and slot.get('repair_meter')=='1':
        return False
    if attempt.get('result') and observed.get('repair_meter',False) is not meter:
        return False
    if slot.get('config') and slot['config']!=attempt['variant']:
        return False
    flags = {'slice_tcp':slice_tcp, 'small_tcp':attempt['variant']=='b4small',
             'pause_guard':grace or attempt['variant'] in ('b4pause','b4margin','b4early'),
             'pause_margin':grace or attempt['variant'] in ('b4margin','b4early'), 'relay_start':attempt['variant']=='b4start',
             'pause_early':grace or attempt['variant']=='b4early'}
    if any(slot.get(k) not in (None, '', 'na', str(int(v))) for k,v in flags.items()):
        return False
    stats = attempt.get('stats') or {}
    if 'grace_switch' in stats or 'pause_grace' in slot or grace:
        count = stats.get('voice',{}).get('lifecycle',{}).get('pause_grace_enabled',0)
        if (slot.get('pause_grace')!=str(int(grace)) or stats.get('grace_switch') is not grace
                or type(count) is not int or count<0 or bool(count)!=grace):
            return False
    if 'early_switch' in stats or flags['pause_early']:
        if stats.get('early_switch') is not flags['pause_early']:
            return False
        if bool(stats.get('voice',{}).get('lifecycle',{}).get('pause_early_enabled'))!=flags['pause_early']:
            return False
    if 'margin_switch' in stats or flags['pause_margin']:
        if stats.get('margin_switch') is not flags['pause_margin']:
            return False
        if flags['pause_margin'] and not stats.get('voice',{}).get('lifecycle',{}).get('pause_margin_enabled'):
            return False
    if 'pause_switch' in stats or flags['pause_guard']:
        if stats.get('pause_switch') is not flags['pause_guard']:
            return False
        if flags['pause_guard'] and (stats.get('kiosk') is not True or stats.get('vad')!=600
                                     or stats.get('barge',False) not in (None,False)):
            return False
    if attempt.get('result') and (
            observed.get('relay_start','')!=('5m' if flags['relay_start'] else '') or
            slice_tcp!=bool(observed.get('slice_tcp')) or tcp_buffer!=observed.get('tcp_buffer','') or
            (attempt['variant']=='b4small')!=bool(observed.get('small_tcp')) or
            (attempt['variant'].startswith(('b3','b4')) and observed.get('trial')!='b3')):
        return False
    if observed and (trace != bool(observed.get('trace_sends')) or
                     guard != bool(observed.get('yield_repeats'))):
        return False
    if attempt['variant']=='A':
        return slot['tx_trace'] == slot['yield_repeats'] == 'na'
    return (slot['tx_trace'],slot['yield_repeats']) == (str(int(trace)),str(int(guard)))


def path_evidence(attempt, final, sampled, interface):
    route = attempt.get('route') or [None, None]
    chosen = final if final else sampled
    fields = ('route','protocol','relay','peerPort')
    stable = bool(final and final.get('sameRoute') and final.get('samePeer') and
                  all(sampled.get(k)==chosen.get(k) for k in fields))
    mode = attempt['mode']
    ice, relay = (('relay','tcp') if mode in LINK_MODES or mode=='relay_tcp' else
                  ('relay','udp') if mode=='relay' else ('prflx',None))
    nic = attempt.get('nic',{}).get(interface)
    ok = (stable and chosen.get('route')==ice and chosen.get('protocol')=='udp'
          and chosen.get('relay')==relay and chosen.get('peerPort') in range(10347,10350)
          and route[0]==route[1] and route[0] and nic and nic>0)
    return dict(route_before=route[0],route_after=route[1],rx_bytes=nic,peer_stable=int(stable),
                ice=chosen.get('route'),protocol=chosen.get('protocol'),relay=chosen.get('relay'),
                port=chosen.get('peerPort'),route_ok=int(bool(ok)))


def link_evidence(attempt):
    wires = attempt.get('wires',[])
    if not wires:
        return {}
    mode = attempt['mode']
    if len(wires)!=1 or mode not in LINK_MODES:
        return dict(timer='ambiguous',link_bytes=sum(w['read'] for w in wires))
    w = wires[0]
    port,profile,calibrated,shape = LINK_MODES[mode]
    valid = (w['port']==port and w['profile']==profile and w['shaped']==shape
             and w['timer']==('credit16-v1' if calibrated else 'legacy'))
    reason = w.get('stop_reason')
    if not isinstance(reason,str) or not re.fullmatch(
            r'cancelled|(?:up|down)link_(?:cancel|error|eof)(?:\+downlink_(?:cancel|error|eof))?',reason):
        reason = None
    return dict(profile='tcp6-stall300-period6' if valid and profile=='weak' and shape else mode,
                timer=w['timer'] if valid else 'mismatch',proxy_port=w['port'],link_bytes=w['read'],
                link_written=w['written'],link_drained=w['drained'],link_closed=int(w['closed']),
                link_elapsed_ms=w['elapsed_ms'],link_blocks=w['blocks'],pauses=w['pauses'],
                link_stop=reason,**sequence(w,'flow_ms','last_read_ms','max_read_gap_ms'),
                hold_ms=w['hold_ms'],drain_ms=w['drain_ms'],longest_hold_ms=w['longest_hold_ms'],
                longest_drain_ms=w['longest_drain_ms'])


def p95(values):
    if values:
        return sorted(values)[math.ceil(.95*len(values))-1]


def fields_for(attempt,slot,partial,media,interface):
    result=attempt.get('result',{})
    probe=result.get('probe',{})
    wakes=probe.get('wakeTrace',partial.get('wakes')) or [{}]
    sample=wakes[0]
    late=partial.get('late') or []
    verdicts=[wake_verdict(w,late if i==len(wakes)-1 else []) for i,w in enumerate(wakes)]
    wake=next((v for v in verdicts if v!='on_time'),verdicts[0])
    status='ok' if result and wake=='on_time' else ('review' if wake=='on_time' else wake)
    stats=attempt.get('stats',{})
    if attempt.get('parallel') or (stats and not stats.get('live_idle')):
        status='parallel'
    if not result and attempt.get('error')=='interrupted by guard':
        status='guard_stop'
    if result and (result.get('shortInputs') or result.get('timingGaps')):
        status='speech_review'
    overflow=result.get('frameOverflow',partial.get('overflow'))
    if overflow and status=='ok':
        status='timing_review'
    if stats.get('model')!=slot['model'] or not matches_plan(attempt,slot):
        if status=='ok':
            status='plan_mismatch'
    def total(name):
        values = [m[name] for m in media if name in m]
        return sum(values) if values else None
    def peak(name):
        return max((m[name] for m in media if name in m),default=None)

    transport=result.get('transport') or {}
    render=result.get('render',{})
    renders=render.get('stats') or {}
    release=result.get('afterClose')
    idle=stats.get('trial_idle')
    released=bool(idle and (release.get('active')==0 if release is not None else attempt['variant']=='A'))
    shapes=result.get('shapes',[])
    edges=result.get('samples',{}).get('edges',[])
    av=result.get('samples',{}).get('avMs',[])
    path=path_evidence(attempt,result,result.get('routeSample') or partial.get('routeSample') or {},interface)
    wire=link_evidence(attempt)
    seconds=result.get('seconds')
    if result and (not path['route_ok'] or not released or (attempt['mode'] in LINK_MODES and
            wire.get('timer') in (None,'ambiguous','mismatch'))):
        if status=='ok':
            status='environment_review'
    gpu=re.fullmatch(r'(\d+),\s*(\d+)',stats.get('gpu',''))
    mem=re.fullmatch(r'([0-9.]+)([MG])iB / [\d.]+[MG]iB',stats.get('mem',''))
    return dict(slot=slot['slot'],block=slot['block'],arm=slot['arm'],mode=attempt['mode'],
        utc=attempt['utc'],status=status,build=attempt.get('build'),site=stats.get('live_id'),
        model=stats.get('model'),entry=attempt['entry'],test=attempt['bench'][:16],
        config=attempt['variant'],parallel=int(bool(attempt.get('parallel') or status=='parallel')),
        browser=result.get('browser'),probe_version=attempt.get('browser_probe','')[:16],
        overflow=overflow,material=render.get('material'),lip=render.get('backend'),
        stable=renders.get('lip_stability'),target_fps=renders.get('video_fps'),
        precision=render.get('precision'),codec=render.get('codec'),**path,**wire,
        width=result.get('width'),height=result.get('height'),seconds=seconds,
        decode_fps=result.get('fps'),submit_fps=result.get('submittedFps'),callback_fps=result.get('presentedFps'),
        max_gap_ms=probe.get('maxGap'),freezes=result.get('freezes'),freeze_ms=result.get('freezeMs'),
        video_lost=result.get('lost'),audio_lost=result.get('audioLost'),dropped=result.get('framesDropped'),
        concealed=result.get('concealed'),nack=result.get('nack'),pli=result.get('pli'),
        detail=round(statistics.median(edges),2) if edges else None,
        av_ms=round(statistics.median(map(abs,av)),2) if av else None,av_p95=p95(list(map(abs,av))),
        mbps=round(result['videoBytes']*8e-6/seconds,3) if seconds and 'videoBytes' in result else None,
        video_bytes=result.get('videoBytes'),audio_bytes=result.get('audioBytes'),
        aligned=renders.get('alignment_checks'),speech=renders.get('speech_frames'),
        errors=renders.get('alignment_errors'),gaps=renders.get('speech_gaps'),
        history=result.get('history'),pacing=transport.get('pacing'),playout=transport.get('playout_ms'),
        tx_trace=int(bool(transport.get('trace_sends'))) if result else None,
        sliced=total('tcp_sliced_frames'),buffer_policy=transport.get('tcp_buffer'),held=total('playout_held'),
        align_samples=total('playout_align'),align_eligible=total('playout_eligible'),
        align_active=sum(w.get('playout_target_ms')==240 for w in media) if media else None,
        small_frames=total('tcp_small_frames'),small_spread=total('tcp_small_spread'),
        slice_enabled=transport.get('slice_tcp'),small_enabled=transport.get('small_tcp',False) if transport else None,
        pause_enabled=stats.get('pause_switch'),margin_enabled=stats.get('margin_switch'),
        early_enabled=stats.get('early_switch'),
        **({'grace_enabled':stats['grace_switch']} if 'grace_switch' in stats else {}),
        pause_vad=stats.get('vad'),pause_kiosk=stats.get('kiosk'),pause_barge=stats.get('barge'),
        relay_start=transport.get('relay_start'),initial_frames=peak('initial_video_frames'),
        initial_bytes=peak('initial_video_bytes'),start_frames=peak('relay_start_frames'),
        start_exit=peak('relay_start_exit'),
        final_windows=total('tx_final'),feedback_peak=peak('feedback_gap_ms'),
        tx_video_bytes=total('tx_video_bytes'),tx_rtx_bytes=total('tx_rtx_bytes'),tx_audio_bytes=total('tx_audio_bytes'),
        audio_interval=peak('tx_audio_interval_ms'),video_interval=peak('tx_video_interval_ms'),
        burst_peak=peak('max_burst_bytes'),nack_requests=total('nack_requests'),
        missed=total('history_misses'),age_512_1023=total('nack_age_512_1023'),
        coalesced=total('nack_coalesced'),rtt_skips=total('nack_rtt_skips'),rtt_peak=peak('rtt_ms'),
        **({key: total(key) for key in ('repair_meter','repair_guard','repair_first','repair_repeats',
                                         'repair_candidates','repair_payload')}
           if attempt['variant'] in ('b4observe','b4rtt') else {}),
        audio_buf_peak=peak('audio_buffer_ms'),video_buf_peak=peak('video_buffer_ms'),
        windows=len(media),tx_video=total('tx_video_completed'),tx_audio=total('tx_audio_completed'),
        tx_rtx=total('tx_rtx_completed'),window_freeze_ms=total('freeze_ms'),
        window_vloss=total('video_lost'),window_aloss=total('audio_lost'),
        released=released,restarts=stats.get('restart'),observed=result.get('remoteAudio'),
        metered=result.get('meteredVoice'),shape_checks=len(shapes) if result else None,
        head_tail=sum(bool(s.get('head') and s.get('tail')) for s in shapes) if result else None,
        probe_gaps=len(result['timingGaps']) if 'timingGaps' in result else None,
        gpu0_used_mib=int(gpu[1]) if gpu else None,gpu0_util=int(gpu[2]) if gpu else None,
        container_mib=round(float(mem[1])*(1024 if mem[2]=='G' else 1),2) if mem else None,
        reconnect_ms=result.get('reconnectMs'),wake_checks=len(verdicts) if wakes[0] else None,
        questions=len(result.get('turns',[])),wake_status=wake,play_ms=sample.get('playMs'),
        done_ms=sample.get('doneMs'),checked_ms=sample.get('checkedMs'),count_at_check=sample.get('countAtCheck'),
        first_ms=sample.get('firstMs'),second_ms=sample.get('secondMs'),tail_samples=len(late))


def link_samples(attempt):
    """Ignore captures made before flow attribution, retain only counters."""
    reason = attempt.get('tcp_reason')
    valid = ('consistent', 'no_closed_proxy', 'insufficient_traffic', 'multiple_candidates',
             'insufficient_samples', 'flow_changed', 'missing_ack', 'counter_reset', 'byte_mismatch')
    if reason not in valid:
        reason = None
    tcp = attempt.get('attributed_tcp', []) if reason == 'consistent' else []
    relay = attempt.get('relay_samples', [])
    return tcp, relay, dict(tcp_reason=reason, **network_summary(tcp, relay))


def collect(source, slots, interface):
    """source is an isolated output directory. Never export raw probes or errors."""
    attempts=[json.loads(line) for line in (source/'ab.jsonl').read_text(encoding='utf8').splitlines()]
    if not slots or len(attempts)!=len(slots) or len({s['slot'] for s in slots})!=len(slots):
        raise ValueError('Each attempt must have its own slot, including failures')
    tables={name:[] for name in ('runs','turns','windows','media','frames','streams','av','late','proxy','tcp',
                                  'relay','jitter','wake','events')}
    seen=set()
    last={}
    for attempt,slot in zip(attempts,slots):
        key=attempt['key']
        if not re.fullmatch(r'[0-9a-f]{12}',key) or not re.fullmatch(r'[a-z0-9_]+',attempt['mode']):
            raise ValueError('Invalid trial identity')
        run=key+'-'+attempt['mode']
        if run in seen:
            raise ValueError('Reused trial')
        seen.add(run)
        path=source/(run+'.partial')
        partial=json.loads(path.read_text(encoding='utf8')) if path.is_file() else {}
        # Legacy runner aliases apply to the scenario, never to its file key.
        if attempt['mode'] in ('guard','brief'):
            attempt = dict(attempt,mode={'guard':'tcp_probe','brief':'weak_probe'}[attempt['mode']])
        result=attempt.get('result',{})
        history=attempt.get('stats',{}).get('media',[])
        media=media_delta(history,last.get(key,[]))
        last[key]=history
        frames=list(frame_rows(result.get('frameTrace',partial.get('frames',[]))))
        row=fields_for(attempt,slot,partial,media,interface)
        add_pressure(tables,row,attempt,slot,run)
        if len(result.get('parts',[]))!=row['questions'] and row['status']=='ok':
            row['status']='timing_review'
        tcp, relay, link = link_samples(attempt)
        tables['runs'].append(dict(run=run,frames=len(frames),**row,**link))
        export_voice(tables, run, attempt)
        for n,w in enumerate(media,1):
            clean={k:v for k,v in w.items() if type(v) in (int,float)
                   and k not in ('window','turn_id','release_id','ssrc','user_id','session_id',
                                 'clock_video_phase','clock_audio_phase')}
            tables['media'].append(dict(run=run,window=n,**clean))
        for w in incidents(media):
            tables['windows'].append(dict(run=run,window=w['window'],time_ms=w['time_ms'],reasons=w['reasons']))
        tables['frames'].extend(dict(run=run,**w) for w in frames)
        for n,record in enumerate(result.get('jitter') or [],1):
            keys=('audio_ms','video_ms','audio_jitter_ms','video_jitter_ms','concealed','accelerated')
            if len(record)==len(keys):
                tables['jitter'].append(dict(run=run,sample=n,**sequence(dict(zip(keys,record)),*keys)))
        for n,w in enumerate(result.get('probe',{}).get('wakeTrace') or partial.get('wakes') or [],1):
            tables['wake'].append(dict(run=run,sample=n,**sequence(w,'playMs','firstMs','secondMs',
                'doneMs','checkedMs','countAtCheck')))
        for n,event in enumerate(result.get('eventTrace') or partial.get('events') or [],1):
            selected=event.get('selected')
            tables['events'].append(dict(run=run,attempt=n,
                selected=selected if selected in ('prflx','host','srflx','tcp','tls','udp') else None,
                **sequence(event,'tier','probe','ms','offerMs','answerMs','readyMs','frameMs','injected',
                           'failureMs','reflexiveMs','closedMs')))
        for n,v in enumerate(result.get('samples',{}).get('avMs',[]),1):
            tables['av'].append(dict(run=run,sample=n,av_ms=v))
        for w in partial.get('late',[]):
            tables['late'].append(dict(run=run,**sequence(w,'sincePlay','sinceDone','audible','firstMs','secondMs',
                'meterRunning','packets','lost','concealed','energy','bufferSeconds','emitted')))
        for n,answer in enumerate(result.get('turns',[])):
            timing=result.get('parts',[])
            details=timing[n] if len(timing)==row['questions'] else {}
            tables['turns'].append(dict(run=run,turn=n+1,
                **sequence(answer,'firstMs','asrMs','modelMs','renderMs','browserMs'),
                **sequence(details,'vad_ms','endpoint_asr_ms','endpoint_input_ms','endpoint_release_ms',
                           'pcm_pack_ms','input_wait_ms','lookahead_ms','infer_batch_ms','compose_push_ms',
                           'rtc_queue_ms','trim_ms','initial_frames','first_chunk_ms','track_callback_ms',
                           'created_to_pcm_ms','stop_to_created_ms','stop_to_pcm_ms')))
        for i,streams in enumerate(attempt.get('streams',[]),1):
            for j,s in enumerate(streams,1):
                tables['streams'].append(dict(run=run,flow=i,stream=j,**sequence(s,'packets','size','missing','late')))
        for i,wire in enumerate(attempt.get('wires',[]),1):
            for point in wire['points']:
                tables['proxy'].append(dict(run=run,flow=i,**dict(zip(
                    ('elapsed_ms','read','written','drained','pauses','hold_ms','drain_ms'), point,strict=True))))
        # The old sampler cannot identify the test socket. Only import
        # explicitly attributed samples collected by a scoped probe.
        for u in relay:
            tables['relay'].append(dict(run=run,**sequence(u,'ms','relay_rx_bytes','kernel_drops')))
        for t in tcp:
            tables['tcp'].append(dict(run=run,**sequence(t,'ms','queue','notsent','bytes_retrans',
                'rwnd_limited','rtt','bytes_sent','bytes_acked','snd_wnd','unacked','lost','cwnd')))
    return tables


def write_tables(tables, dest):
    dest.mkdir(parents=True,exist_ok=False)
    for name,items in tables.items():
        if name in ('frames','media','clocks'):
            body=''.join(json.dumps(w,allow_nan=False,separators=(',',':'))+'\n' for w in items)
            (dest/(name+'.jsonl.gz')).write_bytes(gzip.compress(body.encode(),mtime=0))
        else:
            with (dest/('avatar-engine-rtc-'+name+'.csv')).open('w',encoding='utf8',newline='') as f:
                keys=list(dict.fromkeys(k for row in items for k in row)) or ['run']
                writer=csv.DictWriter(f,fieldnames=keys,lineterminator='\n')
                writer.writeheader()
                writer.writerows(items)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('slots',type=Path,help='Resolved run manifest, one row per attempt')
    parser.add_argument('dest',type=Path)
    parser.add_argument('--interface',required=True,help='Adapter verified with Find-NetRoute before the trials')
    args=parser.parse_args()
    with args.slots.open(encoding='utf-8-sig',newline='') as src:
        summary=collect(args.source,list(csv.DictReader(src)),args.interface)
    write_tables(summary,args.dest)
