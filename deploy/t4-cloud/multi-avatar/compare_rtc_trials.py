"""Summarize matched transport trials. Keep models and media paths separate."""
import argparse
from collections import defaultdict
import csv
import json
import math
from pathlib import Path
from statistics import median

MODES = ('ordinary','relay','relay_tcp','weak','calibrated','calibrated_rate')


def verify_strict(row):
    """Reject unverifiable comparisons without dropping them from observed()."""
    if any(not row.get(k) for k in ('test','browser','build','site','material','lip',
                                    'precision','codec','route_before','port','config')):
        raise ValueError('Incomplete identity '+row['run'])
    if (row.get('parallel')!='0' or row.get('wake_status')!='on_time'
            or row.get('entry')!='6445' or row.get('route_before')!=row.get('route_after')
            or int(row.get('rx_bytes') or 0)<=0 or row.get('tx_trace')!='0'
            or row.get('target_fps')!='50' or row.get('peer_stable')!='1'
            or int(row.get('overflow') or 0)):
        raise ValueError('Review site, route or wake '+row['run'])
    if row['mode'] in ('calibrated','calibrated_rate'):
        stalled = row['mode']=='calibrated'
        read = int(row.get('link_bytes') or 0)
        written = int(row.get('link_written') or 0)
        drained = int(row.get('link_drained') or 0)
        if (row.get('timer')!='credit16-v1' or row.get('proxy_port')!=('19492' if stalled else '19493')
                or row.get('link_closed')!='1' or not 0<drained<=written<=read
                or read-drained>16384 or (not stalled and row.get('pauses')!='0')
                or (stalled and int(row.get('pauses') or 0)<1)):
            raise ValueError('Missing calibrated flow '+row['run'])
    elif row['mode']!='weak' and (row.get('timer') or row.get('proxy_port')):
        raise ValueError('Unexpected loopback evidence '+row['run'])


def distribution(values, *, signed=False):
    values = sorted(map(float, values))
    if not values or not all(math.isfinite(v) and (signed or v >= 0) for v in values):
        raise ValueError("Missing or invalid metric")
    return dict(median=round(median(values), 3), p95=values[math.ceil(.95*len(values))-1],
                low=values[0], high=values[-1])


SWITCHES = {'small': ('b4slice', 'b4small'), 'pause': ('b4slice', 'b4margin'),
            'repair': ('b4observe', 'b4rtt'),
            'early': ('b4slice','b4early'), 'probe': ('b4margin','b4early'),
            'grace': ('b4early','b4grace'),
            'opus': ('b4slice','b4slice'),
            'pressure': ('b4slice','b4slice'),
            'display': ('b4slice','b4slice'),
            'receiver': ('b4slice','b4slice'),
            'clock': ('b4slice','b4clock'),
            'main': ('b4slice','b4main'), 'rates': ('b4slice','b4rates'),
            'initial-route': ('b4slice','b4slice'),
    'repair-budget': ('b4slice','b4slice'),
            'repair-burst': ('b4slice','b4slice'),
            'markers': ('b4slice','b4slice'),
            'send-time': ('b4rates','b4rates'),
            'relay-start': ('b4slice', 'b4start'), 'align': ('b4slice','b4align')}


def verify_switch(row, switch, enabled):
    """A same-binary experiment needs evidence of the setting on each peer."""
    if (row.get('config') != SWITCHES[switch][int(enabled)] or row.get('slice_enabled')!='True'
            or row.get('small_enabled')!=str(switch=='small' and enabled)
            or row.get('pause_enabled')!=str(switch in ('probe','grace') or switch in ('pause','early') and enabled)
            or (switch!='grace' and row.get('grace_enabled')=='True')
            or (row.get('buffer_policy') or '')!=('align' if switch=='align' and enabled else '')
            or row.get('pause_vad')!='600'
            or row.get('pause_kiosk')!='True' or row.get('pause_barge')!='False'):
        raise ValueError('Unverified runtime switch '+row['run'])
    if switch == 'markers':
        setting = 'measured' if enabled else 'absent'
        if (row.get('marker_status') != setting or row.get('marker_flag') != str(int(enabled))
                or row.get('mode') not in ('calibrated', 'calibrated_rate')
                or row.get('reader_limit') != '65536' or row.get('reader_verified') != '1'
                or row.get('reader_overflow') != '0' or row.get('reader_invalid') != '0'
                or row.get('reader_readout') != row.get('link_bytes')
                or row.get('tcp_reason') != 'consistent' or row.get('margin_enabled') != 'False'
                or row.get('early_enabled') == 'True' or row.get('relay_start') or row.get('repair_meter')):
            raise ValueError('Unverified marker observer ' + row['run'])
        fields = ('callbacks', 'matched', 'intervals', 'clean', 'pending')
        if enabled:
            values = [row.get('marker_' + k) or '' for k in fields]
            if any(not value.isascii() or not value.isdecimal() for value in values):
                raise ValueError('Missing marker coverage ' + row['run'])
            frames, matched, pairs, clean, pending = map(int, values)
            if (not 100 <= matched <= frames <= 6000 or matched < frames * .95
                    or frames != pairs + 1 or not 100 <= clean <= pairs or clean < .7 * pairs
                    or frames != int(row.get('frames') or 0) or pending > 8192
                    or round(matched / frames, 6) != float(row.get('marker_coverage') or 0)):
                raise ValueError('Inconsistent marker coverage ' + row['run'])
        elif any(row.get('marker_' + k) for k in (*fields, 'coverage')):
            raise ValueError('Unexpected marker samples ' + row['run'])
    elif row.get('marker_status') or row.get('marker_flag'):
        raise ValueError('Unexpected marker setting ' + row['run'])
    if switch == 'initial-route':
        from rtc_initial_route_audit import verify_summary
        verify_summary(row, enabled)
    elif row.get('initial_result') or row.get('initial_route'):
        raise ValueError('Unexpected initial route trial ' + row['run'])
    if switch == 'repair-budget':
        from rtc_repair_budget_audit import verify_summary
        verify_summary(row, enabled)
    elif row.get('repair_budget') or row.get('budget_result'):
        raise ValueError('Unexpected repair budget trial ' + row['run'])
    if switch == 'repair-burst':
        mode = 'yield' if enabled else 'observe'
        fields = ('windows', 'calls', 'tcp', 'groups', 'yields', 'us', 'peak_us', 'triggered_windows')
        if (row.get('repair_burst') != mode or row.get('burst_result') != 'measured'
                or row.get('margin_enabled') != 'False' or row.get('early_enabled') == 'True'
                or row.get('relay_start') or row.get('mode') not in ('ordinary', 'calibrated')
                or any(not (row.get('burst_' + k) or '').isascii() or
                       not row['burst_' + k].isdecimal() for k in fields)):
            raise ValueError('Missing repair burst evidence ' + row['run'])
        windows, calls, tcp, groups, yields, wait, peak, active = (
            int(row['burst_' + k]) for k in fields)
        base = [int(row.get(k) or -1) for k in ('nack_requests', 'missed', 'coalesced')]
        if (str(windows) != row.get('windows') or not windows or min(base) < 0
                or calls != base[0] - base[1] - base[2] or not 8*groups <= tcp <= calls
                or (row['mode'] == 'ordinary' and tcp) or yields != groups * int(enabled)
                or active > min(groups, windows) or bool(active) != bool(groups)
                or peak > wait or wait > peak * windows or (not yields and wait)):
            raise ValueError('Contradictory repair burst counters ' + row['run'])
    elif row.get('repair_burst') or row.get('burst_result'):
        raise ValueError('Unexpected repair burst trial ' + row['run'])
    if switch=='display':
        if (row.get('display_result')!=('measured' if enabled else 'off')
                or row.get('mode') not in ('ordinary','calibrated')
                or row.get('margin_enabled')!='False' or row.get('early_enabled')=='True'
                or row.get('relay_start') or row.get('repair_meter') or row.get('meter_result')):
            raise ValueError('Unexpected display measurement '+row['run'])
        if enabled:
            fields=('matched','callbacks','submissions','submitted_without_callback',
                    'rtp_valid','rtp_steps','rtp_excess','submission_excess','total_delta',
                    'dropped_delta','raf_intervals')
            m={k:int(row.get('display_'+k) or -1) for k in fields}
            frames=int(row.get('frames') or 0)
            if (min(m.values())<0 or row.get('display_rtp_unknown')!='0'
                    or not 100<=m['matched']<=min(frames,m['callbacks'])
                    or m['matched']*100<98*max(frames,m['callbacks'])
                    or m['submissions']!=m['callbacks']-1+m['submitted_without_callback']
                    or m['rtp_valid']!=m['callbacks']-1 or not m['raf_intervals']
                    or m['rtp_steps']-m['submissions']!=m['rtp_excess']-m['submission_excess']
                    or not 0<=m['dropped_delta']<=m['total_delta'] or not m['total_delta']):
                raise ValueError('Incomplete display evidence '+row['run'])
        elif any(v for k,v in row.items() if k.startswith('display_') and k!='display_result'):
            raise ValueError('Display measurement in control '+row['run'])
    elif row.get('display_result'):
        raise ValueError('Unexpected display trial '+row['run'])
    if switch=='opus':
        if (row.get('opus_result')!=('guard' if enabled else 'control')
                or row.get('opus_traced')!='False' or not row.get('windows')
                or row.get('opus_windows')!=row.get('windows')
                or int(row['windows'])<=0 or row.get('mode') not in ('ordinary','calibrated')):
            raise ValueError('Opus trial state unverified '+row['run'])
    elif row.get('opus_result'):
        raise ValueError('Unexpected Opus group '+row['run'])
    if switch=='clock':
        if (row.get('clock_result')!=('observed' if enabled else 'off')
                or row.get('margin_enabled')!='False' or row.get('early_enabled')=='True'
                or row.get('relay_start') or row.get('repair_meter') or row.get('meter_result')):
            raise ValueError('Unexpected clock trace state '+row['run'])
        if enabled:
            joined,total=int(row.get('clock_joined') or 0),int(row.get('clock_total') or 0)
            if (joined<100 or not joined<=total or joined*10<total*9 or
                    total!=int(row.get('frames') or 0) or
                    not math.isfinite(float(row.get('clock_signed_ms') or 'nan')) or
                    not 0<=float(row.get('clock_abs_p95_ms') or 'nan')<120000):
                raise ValueError('Incomplete playback clock trace '+row['run'])
        elif row.get('clock_joined') or row.get('clock_measured'):
            raise ValueError('Unexpected receiver clock trace '+row['run'])
    elif row.get('clock_result'):
        raise ValueError('Unexpected media clock group '+row['run'])
    if switch=='send-time':
        mode='pace' if enabled else 'observe'
        keys=('waited','measured','changed','other_task','missing','unstable','total_us','peak_us','wait_us')
        values={k:int(row.get('stamp_'+k) or -1) for k in keys}
        n=values['measured']
        if (row.get('stamp_result')!='measured' or row.get('stamp_mode')!=mode
                or row.get('mode') not in ('ordinary','calibrated')
                or int(row.get('stamp_windows') or -1)!=int(row['windows'])
                or int(row.get('meter_samples') or -1)!=int(row['windows'])
                or min(values.values())<0 or not n
                or values['waited']!=n+sum(values[k] for k in ('other_task','missing','unstable'))
                or values['changed']!=n*int(enabled)
                or not 0<values['peak_us']<=50_000
                or not max(n,values['peak_us'])<=values['total_us']<=n*values['peak_us']
                or not n<=values['wait_us']<=n*50_000
                or abs(values['wait_us']-values['total_us'])>5001*n):
            raise ValueError('Missing waited packet evidence '+row['run'])
    elif row.get('stamp_result') or row.get('stamp_mode'):
        raise ValueError('Unexpected send-time measurement '+row['run'])
    if switch in ('rates','send-time'):
        metered=enabled or switch=='send-time'
        if (row.get('meter_result')!=('observed' if metered else 'off')
                or row.get('margin_enabled')!='False' or row.get('early_enabled')=='True'
                or row.get('relay_start') or row.get('repair_meter')):
            raise ValueError('Unexpected rate trace state '+row['run'])
        if metered and (row.get('rate_start')!='8000000' or row.get('rate_open')!='8000000'
                         or int(row.get('rate_payload') or 0)<=0 or row.get('rate_errors')!='0'
                         or int(row.get('rate_first_rtp') or 0)<=int(row['rate_payload'])):
            raise ValueError('Missing first frame trace '+row['run'])
    elif row.get('meter_result'):
        raise ValueError('Unexpected rate trace '+row['run'])
    if switch=='main':
        profiles=('4d002a',) if enabled else ('42002a','42e02a')
        if (row.get('encoding_case')!=('main' if enabled else 'baseline') or row.get('encoding_check')!='ok'
                or row.get('encoding_answer') not in profiles or row.get('encoding_rtx')!='True'
                or row.get('relay_start') or row.get('margin_enabled')!='False'
                or row.get('early_enabled')=='True' or row.get('recovery_case')
                or not 96<=int(row.get('encoding_pt') or 0)<=127
                or not 1<=int(row.get('encoding_keys') or 0)<=int(row.get('encoding_decoded') or 0)):
            raise ValueError('Missing negotiated video format '+row['run'])
        if enabled:
            if (row.get('encoding_status')!='bound' or int(row.get('encoding_headers') or 0)<1
                    or row.get('encoding_errors')!='0'
                    or not 0<int(row.get('encoding_target') or 0)<=6800000):
                raise ValueError('Missing Main encoder evidence '+row['run'])
        elif any(row.get(k) for k in ('encoding_headers','encoding_status','encoding_target','encoding_errors')):
            raise ValueError('Trial encoder observed on control '+row['run'])
    elif row.get('encoding_case'):
        raise ValueError('Unexpected codec trial '+row['run'])
    if switch=='pressure':
        limit=524288 if enabled else 65536
        if (row['mode'] not in ('calibrated','calibrated_rate') or row.get('relay_start')
                or row.get('margin_enabled')!='False' or row.get('early_enabled')=='True'
                or row.get('reader_verified')!='1' or row.get('reader_limit')!=str(limit)
                or row.get('reader_readout')!=row.get('link_bytes')
                or row.get('reader_overflow')!='0' or row.get('reader_invalid')!='0'
                or row.get('tcp_reason')!='consistent' or row.get('repair_meter')):
            raise ValueError('Missing test receiver evidence '+row['run'])
    elif switch!='markers' and row.get('reader_verified'):
        raise ValueError('Unexpected reader diagnostics '+row['run'])
    elif switch=='repair':
        # A correctly enabled arm might never have had to delay a repeat.
        # Activation and impact are reported separately, including zero hits.
        meter, guard, first, repeats, candidates, payload, requests, missed, merged = (
            int(row.get(k) or -1) for k in ('repair_meter','repair_guard','repair_first','repair_repeats',
                'repair_candidates','repair_payload','nack_requests','missed','coalesced'))
        if (row['mode'] not in ('calibrated','relay_tcp') or row.get('relay_start')
                or row.get('margin_enabled')!='False' or row.get('early_enabled')=='True'
                or not 0<meter<=int(row['windows']) or guard!=meter*int(enabled)
                or min(first, repeats, candidates, payload, missed, merged)<0
                or first+repeats+missed!=requests or merged>repeats or candidates>repeats
                or bool(payload)!=bool(candidates)
                or (enabled and (int(row.get('rtt_skips') or -1)!=candidates or candidates>merged))
                or (not enabled and row.get('rtt_skips'))):
            raise ValueError('Missing or inconsistent repair counters '+row['run'])
    elif row.get('repair_meter'):
        raise ValueError('Unexpected repair instrumentation '+row['run'])
    elif switch=='receiver':
        period=50 if enabled else 1000
        n=int(row.get('nic_intervals') or 0)
        valid=int(row.get('nic_valid') or 0)
        if (row.get('nic_verdict')!='measured' or row['mode']!='ordinary' or row.get('relay_start')
                or row.get('margin_enabled')!='False' or row.get('early_enabled')=='True'
                or row.get('nic_period')!=str(period)
                or not 0.8*period<=float(row.get('nic_median') or 0)<=1.2*period
                or n*period<10000 or not 0.9*n<=valid<=n
                or not 0<.9*int(row.get('nic_page_ms') or 0)<=int(row.get('nic_run_ms') or 0)):
            raise ValueError('Missing receiver timing '+row['run'])
    elif row.get('nic_verdict'):
        raise ValueError('Unexpected receiver timing '+row['run'])
    elif switch=='align':
        if (row['mode'] not in ('calibrated','relay_tcp') or row.get('relay_start')
                or row.get('margin_enabled')!='False' or row.get('early_enabled')=='True'):
            raise ValueError('Mixed buffer trial '+row['run'])
        if enabled:
            samples=int(row.get('align_samples') or -1)
            eligible=int(row.get('align_eligible') or -1)
            active=int(row.get('align_active') or -1)
            if (not 0<=eligible<=samples or not 0<=active<=samples or samples<=0
                    or row['mode']=='calibrated' and not (active and eligible)
                    or active and not eligible):
                raise ValueError('Missing paired buffer evidence '+row['run'])
        elif (row.get('align_samples') or row.get('align_eligible') or row.get('align_active')!='0'):
            raise ValueError('Unexpected paired buffer on control '+row['run'])
    elif switch=='relay-start':
        if (row['mode'] not in ('calibrated','relay_tcp') or row.get('initial_frames')!='50'
                or int(row.get('initial_bytes') or 0)<=0 or row.get('margin_enabled')!='False'
                or (row.get('relay_start') or '')!=('5m' if enabled else '')):
            raise ValueError('Unverified relay initial window '+row['run'])
        if enabled:
            count=int(row.get('start_frames') or -1)
            if not (1<=count<50 and row.get('start_exit')=='1'
                    or count==50 and row.get('start_exit')=='2'):
                raise ValueError('No matching encoder startup evidence '+row['run'])
        elif row.get('start_frames') or row.get('start_exit'):
            raise ValueError('Unexpected hint on control '+row['run'])
    elif switch=='grace':
        if (row['mode']!='ordinary' or row.get('margin_enabled')!='True'
                or row.get('early_enabled')!='True' or row.get('grace_enabled')!=str(enabled)):
            raise ValueError('Missing bounded pause evidence '+row['run'])
    elif switch in ('pause','early','probe'):
        if (row['mode']!='ordinary' or row.get('margin_enabled')!=str(switch=='probe' or enabled)
                or (switch!='pause' and row.get('early_enabled')!=str(enabled))
                or (switch=='pause' and row.get('early_enabled')=='True')):
            raise ValueError('Unknown pause mode '+row['run'])
    elif switch=='small':
        targets = int(row.get('small_frames') or -1)
        actual = int(row.get('small_spread') or -1)
        if (row['mode'] not in ('calibrated','relay_tcp') or targets<=0
                or not 0<=actual<=targets or (actual>0)!=enabled):
            raise ValueError('No matching small frame evidence '+row['run'])


def summarize(runs, turns, reference, candidate, blocks, *, model='plus', mode='ordinary',
              previous_control=False, strict=False, switch=None):
    if mode not in MODES or model not in ('flash','plus'):
        raise ValueError('Unsupported comparison')
    count = 6 if mode=='ordinary' else 3
    path = {'ordinary':('prflx',''), 'relay':('relay','udp'), 'relay_tcp':('relay','tcp'),
            'weak':('relay','tcp'), 'calibrated':('relay','tcp'), 'calibrated_rate':('relay','tcp')}[mode]
    if reference == candidate or not blocks:
        raise ValueError("Distinct arms and at least one block required")
    if switch is not None and switch not in SWITCHES:
        raise ValueError('Unknown switch')
    strict = strict or mode in ('calibrated','calibrated_rate') or switch is not None
    if strict:
        if previous_control or len(set(blocks))!=len(blocks):
            raise ValueError('Independent blocks required')
        selected = [r for r in runs if r['block'] in blocks]
        if any(r['mode']!=mode or r['arm'] not in (reference,candidate) for r in selected):
            raise ValueError('Unexpected trial in strict block')
        if len({r['run'] for r in runs})!=len(runs):
            raise ValueError('Duplicate trial identifier')
    if previous_control:
        # A B1 B1 A B2 B2 A shares a single middle A. Only admit the
        # immediately preceding window of this mode, including failed runs.
        if len(blocks)!=1:
            raise ValueError("Only one block can share a previous control")
        windows=[r for r in runs if r['mode']==mode]
        start=next((i for i,r in enumerate(windows) if r['block']==blocks[0]),0)
        if not start or windows[start-1]['arm']!=reference:
            raise ValueError("No adjacent control")
        runs=[dict(windows[start-1],block=blocks[0]),*windows[start:]]
    order = defaultdict(list)
    sites = defaultdict(set)
    context = set()
    groups = defaultdict(list)
    by_run = defaultdict(list)
    seen = set()
    for t in turns:
        by_run[t['run']].append(t)
    for row in runs:
        if row['block'] not in blocks or row['mode'] != mode or row['arm'] not in (reference,candidate):
            continue
        key = row['run']
        if key in seen or row['status'] != 'ok' or row['route_ok'] != '1':
            raise ValueError('Review window '+key)
        seen.add(key)
        if strict:
            verify_strict(row)
            if switch is None and (row.get('marker_status') or row.get('marker_flag')):
                raise ValueError('Unlabelled marker trial ' + key)
            if switch is None and (row.get('initial_result') or row.get('initial_route')):
                raise ValueError('Unlabelled initial route trial ' + key)
            if switch is None and (row.get('repair_budget') or row.get('budget_result')):
                raise ValueError('Unlabelled repair budget trial ' + key)
            if switch is None and (row.get('repair_burst') or row.get('burst_result')):
                raise ValueError('Unlabelled repair trial ' + key)
            if switch is not None:
                verify_switch(row, switch, row['arm']==candidate)
        if mode=='weak' and row.get('timer') not in ('legacy','',None):
            raise ValueError('Unexpected timer '+key)
        if mode in ('weak','calibrated') and (row.get('profile')!='tcp6-stall300-period6'
                             or int(row.get('pauses') or 0)<1 or int(row.get('link_bytes') or 0)<1):
            raise ValueError('Unverified impairment '+key)
        if mode=='calibrated_rate' and row.get('profile')!='calibrated_rate':
            raise ValueError('Unverified rate-only profile '+key)
        if mode not in ('weak','calibrated','calibrated_rate') and (int(row.get('pauses') or 0) or int(row.get('link_bytes') or 0)):
            raise ValueError('Unexpected link shaping '+key)
        if ((row['width'],row['height'],row['stable']) != ('1080','1920','True')
                or row['released'] != 'True' or int(row['restarts']) or not int(row['windows'])
                or row['model'] != 'qwen-audio-3.1-realtime-'+model
                or (row['ice'],row['relay']) != path or row['protocol']!='udp'):
            raise ValueError('Unexpected stream '+key)
        if (int(row['aligned']) <= 0 or row['speech'] != row['aligned']
                or int(row['gaps']) or int(row['errors'])):
            raise ValueError('Alignment fault '+key)
        if any(int(row[field]) != count for field in ('observed','metered','shape_checks','head_tail')):
            raise ValueError('Incomplete speech observation '+key)
        if [int(t['turn']) for t in by_run[key]] != list(range(1,count+1)):
            raise ValueError('Incomplete turn sequence '+key)
        context.add(tuple(row[k] for k in ('test','entry','port','browser','material','lip','precision','codec'))
                    + (row.get('probe_version'),))
        groups[row['arm']].append(row)
        order[row['block']].append(row['arm'])
        sites[row['block']].add(row['site'])
    if any(len(labels)!=1 or '' in labels for labels in sites.values()):
        raise ValueError("Site changed within a comparison block")
    if len(context) != 1 or set(order) != set(blocks):
        raise ValueError("Different environments or missing blocks")
    if strict and (len({r['route_before'] for r in selected})!=1 or len({r['site'] for r in selected})!=1
                   or len({r['build'] for r in selected})!=(1 if switch is not None else 2)):
        raise ValueError('Changed network, changed site or unexpected package count')
    if switch is not None and len({(r['pacing'],r['history'],r['playout']) for r in selected})!=1:
        raise ValueError('Inconsistent peer settings across switches')
    if any(seq != [reference,candidate,candidate,reference] for seq in order.values()):
        raise ValueError("Incomplete or unordered comparison")
    results = {}
    for arm, windows in groups.items():
        if strict and len({r['config'] for r in windows})!=1:
            raise ValueError('Changed switches '+arm)
        if len({(r['build'],r['pacing'],r['history'],r['playout']) for r in windows}) != 1:
            raise ValueError("Mixed configurations "+arm)
        samples = [t for row in windows for t in by_run[row['run']]]
        summary = dict(n=len(samples),build=windows[0]['build'])
        for field in ('firstMs','asrMs','modelMs','renderMs','browserMs','input_wait_ms',
                      'lookahead_ms','infer_batch_ms','rtc_queue_ms','stop_to_created_ms','created_to_pcm_ms'):
            # WebSocket notices can arrive later than the first RTP audio.
            summary[field] = distribution((t[field] for t in samples),signed=field=='browserMs')
        summary['late_notices'] = sum(float(t['browserMs'])<0 for t in samples)
        for field in ('decode_fps','submit_fps','callback_fps','av_ms','av_p95','detail','mbps',
                      'burst_peak','max_gap_ms'):
            summary[field] = distribution(r[field] for r in windows)
        for field in ('freezes','freeze_ms','video_lost','audio_lost','dropped','nack_requests','missed',
                      'speech','parallel','seconds','concealed','probe_gaps'):
            summary[field] = sum(int(r[field]) for r in windows)
        # The original D sender didn't publish the wider history bucket.
        ages = [r.get('age_512_1023') for r in windows]
        summary['age_512_1023'] = sum(map(int,ages)) if all(x not in ('',None) for x in ages) else None
        if not summary['seconds']:
            raise ValueError('Missing measurement duration')
        summary['concealed_per_second'] = round(summary['concealed']/summary['seconds'],2)
        summary['freeze_ms_per_minute'] = round(60*summary['freeze_ms']/summary['seconds'],2)
        summary['freezes_per_minute'] = round(60*summary['freezes']/summary['seconds'],2)
        # A completed question can coincide with a stalled picture or missing
        # audio packets. Keep the individual windows visible alongside medians.
        summary['media_incidents'] = [
            dict(run=r['run'],submit_fps=float(r['submit_fps']),freezes=int(r['freezes']),
                 freeze_ms=int(r['freeze_ms']),video_lost=int(r['video_lost']),
                 audio_lost=int(r['audio_lost']),dropped=int(r['dropped']))
            for r in windows if any(int(r[k]) for k in
                ('freezes','freeze_ms','video_lost','audio_lost','dropped'))]
        results[arm] = summary
    if any(results[reference][field][q] <= 0 for field in ('firstMs','renderMs') for q in ('median','p95')):
        raise ValueError('Non-positive reference duration')
    change = {field:{which:round((results[candidate][field][which]/results[reference][field][which]-1)*100,2)
                     for which in ('median','p95')} for field in ('firstMs','renderMs')}
    return dict(model=model,mode=mode,results=results,percent=change,
                parallel_review=any(r['parallel'] for r in results.values()),
                media_review=bool(results[candidate]['media_incidents']),
                latency_review=any(x>5 for row in change.values() for x in row.values()))


def read(folder, name):
    with (folder / ('avatar-engine-rtc-'+name+'.csv')).open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def observed(runs, turns, reference, candidate, blocks, *, model='plus', mode='ordinary'):
    """Account for failed sessions as well as slow turns in incomplete blocks."""
    summary = {}
    for arm in (reference, candidate):
        windows = [row for row in runs if row['arm']==arm and row['block'] in blocks
                   and row['mode']==mode]
        if any(row['model']!='qwen-audio-3.1-realtime-'+model
               for row in windows if row['status']=='ok'):
            raise ValueError('Mixed models')
        valid = {row['run'] for row in windows if row['status']=='ok'}
        values = [row['firstMs'] for row in turns if row['run'] in valid]
        summary[arm] = dict(attempts=len(windows), completed=len(valid), n=len(values),
                            failed=[row['run'] for row in windows if row['status']!='ok'],
                            firstMs=distribution(values) if values else None)
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('reference')
    parser.add_argument('candidate')
    parser.add_argument('blocks',nargs='+')
    parser.add_argument('--model',choices=['plus','flash'],default='plus')
    parser.add_argument('--mode',choices=MODES,default='ordinary')
    parser.add_argument('--strict',action='store_true',help='Independent full blocks with inspected path and wake evidence.')
    parser.add_argument('--switch',choices=SWITCHES,help='Strict same-build comparison with measured switch evidence.')
    parser.add_argument('--previous-control',action='store_true',
                        help='Use the adjacent closing control of the preceding block as the opening control.')
    parser.add_argument('--observed',action='store_true',
                        help='Descriptive only. Include incomplete blocks and report failed attempts.')
    args=parser.parse_args()
    if args.observed and args.previous_control:
        parser.error('Overlapping controls are only supported in a matched comparison')
    report = observed if args.observed else summarize
    if (args.strict or args.switch) and args.observed:
        parser.error('Descriptive reports must retain incomplete attempts')
    extra={} if args.observed else dict(previous_control=args.previous_control,strict=args.strict,switch=args.switch)
    print(json.dumps(report(read(args.folder,'runs'),read(args.folder,'turns'),
                            args.reference,args.candidate,args.blocks,model=args.model,mode=args.mode,**extra),indent=2))
