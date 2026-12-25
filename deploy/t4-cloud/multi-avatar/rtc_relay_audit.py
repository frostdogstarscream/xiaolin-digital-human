"""Check the full connection sequence, not just the last ICE selection."""
import csv
import hashlib
import json
from pathlib import Path

from rtc_voice_experiment import audit
from rtc_trial_patch import B416

STATS_CASES = {
    'stuck': ('b4upgrade', 'relay_tcp', 'tcp'),
    'guarded': ('b4stats', 'relay', 'udp'),
}
DEADLINE_CASES = {
    'blocked': ('b4upgrade', 'relay_tcp', 'tcp'),
    'bounded': ('b4upgrade', 'relay', 'udp'),
}
DEADLINE_SHA = 'de588cff5ef7724527d44b6c3439f5fa44add511c3eb13924aa01db622d56bfd'


CASES = {
    'stay': ('b4slice', 'relay_tcp', 'tcp'),
    'recover': ('b4upgrade', 'relay', 'udp'),
    'rollback': ('b4upgrade', 'relay_tcp', 'tcp'),
    'direct': ('b4upgrade', 'fallback', 'prflx'),
}


def number(x):
    return type(x) is int and 0 <= x < 300_000


def ordered(*values):
    return all(number(x) for x in values) and list(values) == sorted(values)


def inspect_trace(events, case):
    """Accept only the registered path. Unknown details are never exported."""
    stats_fault = case in STATS_CASES
    unguarded = case == 'stuck'
    if stats_fault:
        case = 'stay' if unguarded else 'recover'
    fault = case in DEADLINE_CASES
    blocked = case == 'blocked'
    if fault:
        case = 'stay' if blocked else 'recover'
    if case not in CASES:
        raise ValueError('Unknown test case')
    issues = []
    direct = case == 'direct'
    fields = dict(media_attempts=0, direct_probes=0, relay_probes=0, votes=0,
                  first_tcp_ms=None, decision_ms=None, recovery_ms=None, wait_ms=None,
                  spacing_ms=None, max_probe_ms=None, final_route=None)
    if fault:
        fields.update(pending_ms=None, timeout_min_ms=None, timeout_max_ms=None)

    def finish():
        return {**fields, 'issues': '|'.join(dict.fromkeys(issues))}

    if (not isinstance(events, list) or not 3 <= len(events) <= 20 or
            not all(isinstance(e, dict) and type(e.get('probe')) is bool
                    and type(e.get('tier')) is int and 1 <= e['tier'] <= 3 for e in events)
            or not ordered(*(e.get('ms') for e in events))):
        issues.append('missing_or_invalid')
        return finish()

    if any(e.get('stalled',False) is not (fault and e['probe'] and e['tier']==1) for e in events):
        issues.append('stall_injection')
    attempts = [e for e in events if not e['probe']]
    expected = dict(stay=[1, 2, 3], recover=[1, 2, 3, 2],
                    rollback=[1, 2, 3, 2, 3], direct=[1, 2, 3, 1])[case]
    fields['media_attempts'] = len(attempts)
    if [e['tier'] for e in attempts] != expected or events[:3] != attempts[:3]:
        issues.append('route_sequence')
        return finish()
    for n, e in enumerate(attempts):
        injected = n < 2 or (case == 'rollback' and n == 3)
        if e.get('injected', False) is not injected:
            issues.append('injection')
        if n < len(attempts)-1:
            if not ordered(e['ms'], e.get('closedMs'), attempts[n+1]['ms']):
                issues.append('stale_peer')
        elif 'closedMs' in e:
            issues.append('last_peer_closed')
        if injected:
            if any(k in e for k in ('readyMs','selected','frameMs','offerMs')):
                issues.append('injected_media')
            continue
        selected = {1:'prflx', 2:'udp', 3:'tcp'}[e['tier']]
        if (e.get('selected') != selected or not ordered(e['ms'],e.get('readyMs'),e.get('frameMs'))
                or type(e.get('port')) is not int or e['port'] not in range(10347,10350)):
            issues.append('no_selected_playback')

    tcp, final = attempts[2], attempts[-1]
    selected = final.get('selected')
    if selected in ('prflx', 'udp', 'tcp'):
        fields['final_route'] = selected
    if selected != CASES[case][2]:
        issues.append('unexpected_route')
    if not number(tcp.get('frameMs')) or not number(final.get('frameMs')):
        return finish()
    first = fields['first_tcp_ms'] = tcp['frameMs']
    end = final.get('questionsMs')
    if ordered(first, final['frameMs'], end):
        fields['wait_ms'] = end-first
        if not 84_999 <= end-first <= 90_000:
            issues.append('observation_window')
    else:
        issues.append('questions_before_playback')

    if case != 'stay':
        closed = tcp.get('closedMs')
        if ordered(first, closed, final['frameMs']):
            fields.update(decision_ms=closed-first, recovery_ms=final['frameMs']-closed)
        else:
            issues.append('missing_handover')
    else:
        closed = end

    probes = [e for e in events if e['probe']]
    fields['direct_probes'] = sum(e['tier'] == 1 for e in probes)
    fields['relay_probes'] = sum(e['tier'] == 2 for e in probes)
    if stats_fault:
        held, next_read, alive = (tcp.get(k) for k in ('statsHeldMs','statsNextMs','afterHeldMs'))
        later = tcp.get('statsLater', 0)
        if (tcp.get('heldIdle') is not True or not ordered(first, held, alive, closed)
                or not 6000 <= held-first <= 12000 or not 10000 <= alive-held <= 14000):
            issues.append('stats_injection')
        else:
            fields['stats_held_ms'] = held-first
            fields['video_after_ms'] = alive-held
        if unguarded:
            if probes or next_read is not None or later != 0 or 'statsNextMs' in tcp:
                issues.append('unblocked_control')
            return finish()
        if (type(later) is not int or not 10 <= later <= 100 or
                not ordered(held, next_read, alive, closed) or not 1500 <= next_read-held <= 4000):
            issues.append('stats_not_resumed')
        else:
            fields.update(next_read_ms=next_read-held, stats_later=later)
    if blocked:
        # The pre-fix controller cannot start a second check once the
        # description promise sticks. Record its age without inventing an end.
        if len(probes)!=1 or probes[0]['tier']!=1:
            issues.append('unexpected_probe_count')
            return finish()
        probe=probes[0]
        if (not ordered(first,probe['ms'],end) or end-probe['ms'] < 30_000 or
                probe.get('waiting') is not True or probe.get('noStun') is not True or
                any(k in probe for k in ('closedMs','injected','selected','readyMs','frameMs',
                                         'offerMs','reflexiveMs','allocatedMs'))):
            issues.append('stall_not_observed')
        else:
            fields['pending_ms']=end-probe['ms']
        return finish()
    # The 85 s sample must contain two decisions at least 30 s apart.
    required = [1,1] if case in ('stay','direct') else [1,2,1,2]
    if [e['tier'] for e in probes] != required:
        issues.append('probe_sequence')
        return finish()
    previous = first
    durations = []
    for e in probes:
        if not ordered(previous, e['ms'], e.get('closedMs'), closed):
            issues.append('probe_lifetime')
            return finish()
        previous = e['closedMs']
        durations.append(previous-e['ms'])
        if e.get('injected') or any(k in e for k in ('selected','readyMs','frameMs','offerMs')):
            issues.append('probe_media')
        if e.get('waiting') is not True or e.get('idleClose') is not True:
            issues.append('non_idle_probe')
        if e['tier']==1 and not direct:
            if e.get('noStun') is not True or 'reflexiveMs' in e or 'allocatedMs' in e:
                issues.append('unexpected_direct')
        elif ordered(e['ms'], e.get('reflexiveMs' if direct else 'allocatedMs'), previous):
            fields['votes'] += 1
        else:
            issues.append('absent_vote')
    times = [e['ms'] for e in probes if e['tier'] == 1]
    if fault:
        ages=[e['closedMs']-e['ms'] for e in probes if e['tier']==1]
        fields.update(timeout_min_ms=min(ages),timeout_max_ms=max(ages))
        if not 2200 <= min(ages) <= max(ages) <= 3200:
            issues.append('deadline')
    fields['max_probe_ms'] = max(durations)
    fields['spacing_ms'] = times[1]-times[0]
    # Timestamps below are at setLocalDescription after createOffer, not
    # controller entry. Account for the different scheduling at those stages.
    if not 29_500 <= fields['spacing_ms'] <= 60_500:
        issues.append('probe_interval')
    return finish()


def measure_handoff(events, enabled):
    """One TCP frame range, one retirement and at most one accelerated control connect."""
    result=dict(requested=0,confirmed=0,ack_ms=None,retry_ms=None,
                visible_ms=None,presentation_gap_ms=None,handoff_issue='')
    def fail(reason):
        result['handoff_issue']=reason
        return result
    if not isinstance(events,list) or any(not isinstance(e,dict) for e in events):
        return fail('no_trace')
    peers=[e for e in events if e.get('probe') is False]
    if len(peers) not in (4,5):
        return fail('no_transition')
    old,new=peers[2],peers[-1]
    if old.get('selected')!='tcp':
        return fail('not_tcp')
    close,again=old.get('closedMs'),old.get('wsNextMs')
    if not ordered(old.get('frameMs'),old.get('lastCallback'),close,again,
                   peers[3].get('ms'),new.get('firstCallback')):
        return fail('callback_order')
    if not ordered(old.get('lastPresent'),new.get('firstPresent')):
        return fail('presentation_order')
    result.update(retry_ms=again-close,visible_ms=new['firstCallback']-old['lastCallback'],
                  presentation_gap_ms=new['firstPresent']-old['lastPresent'])
    if any('requestCount' in e or 'ackMs' in e or 'releaseMs' in e or 'confirmed' in e
           for e in events if e is not old):
        return fail('unrelated_receipt')
    if enabled:
        if old.get('requestCount')!=1 or not ordered(old.get('releaseMs'),close):
            return fail('missing_request')
        result['requested']=1
        if (old.get('confirmed') is not True or not ordered(close,old.get('ackMs'),again)
                or again-old['ackMs']>100 or again-close>=1500):
            return fail('no_early_retry')
        result.update(confirmed=1,ack_ms=old['ackMs']-old['releaseMs'])
    elif (any(k in old for k in ('requestCount','releaseMs','ackMs','confirmed'))
            or again-close<1490):
        return fail('control_contaminated')
    return result


def verify(source, slots, *, deadline=False, stats=False, handoff=False):
    """Pin the injected harness independently of the existing voice scripts."""
    if sum(map(bool,(deadline,stats,handoff)))>1:
        raise ValueError('Multiple fault injections')
    cases = STATS_CASES if stats else DEADLINE_CASES if deadline else CASES
    if any(p.get('case') not in cases for p in slots):
        raise ValueError('Unknown route trial')
    if deadline:
        for p in slots:
            if (p['arm'], p['sha256']) != (('A', B416) if p['case']=='blocked' else ('B', DEADLINE_SHA)):
                raise ValueError('Wrong deadline parent or candidate')
        tables = audit(source, slots, 'WLAN', separate_archives=True)
    else:
        tables = audit(source, slots, 'WLAN')
    digest = hashlib.sha256((source/'sealed/rtc_relay_upgrade.cjs').read_bytes()).hexdigest()
    port = hashlib.sha256((source/'port.cjs').read_bytes()).hexdigest()
    records = [json.loads(x) for x in (source/'ab.jsonl').read_bytes().splitlines()]
    rows = []
    for w, p, run in zip(records, slots, tables['runs'], strict=True):
        case = p['case']
        if stats and (w.get('injection')!='stats' or
                      p['arm']!=('A' if case=='stuck' else 'B') or
                      p.get('stats_timeout')!=str(int(case=='guarded'))):
            raise ValueError('Missing common stats fault')
        if deadline and w.get('injection')!='deadline':
            raise ValueError('Missing common deadline injection')
        variant,mode=cases[case][:2]
        if handoff:
            proof=hashlib.sha256((source/'sealed/rtc_handoff_probe.cjs').read_bytes()).hexdigest()
            enabled=p['arm']=='B'
            if (p['arm'] not in ('A','B') or case=='stay' or p.get('standby_release')!=str(int(enabled))
                    or w.get('handoff_probe')!=proof or p.get('handoff_probe')!=proof
                    or p['sha256']!='09bcd2a1700cabc63b8738b4ba27189e09341621503b300962fbfcd1ac1260fa'):
                raise ValueError('Unregistered handoff')
            if enabled:
                variant='b4confirm'
        if ((w['variant'], w['mode']) != (variant,mode) or w.get('case') != case or
                w.get('relay_probe') != digest or p.get('relay_probe') != digest or
                w.get('harness') != port or p.get('harness') != port):
            raise ValueError('Unregistered transition or injection script')
        partial = source/(run['run']+'.partial')
        events = w.get('result', {}).get('eventTrace')
        if not events and partial.is_file():
            events = json.loads(partial.read_bytes()).get('events')
        row = inspect_trace(events, case)
        if handoff:
            transition=measure_handoff(events,enabled)
            row.update(transition)
            if transition['handoff_issue']:
                row['issues']=(row['issues']+'|'+transition['handoff_issue']).lstrip('|')
            run.update(release_case='confirm' if enabled else 'normal',
                       release_confirmed=row['confirmed'], release_ack_ms=row['ack_ms'],
                       release_visible_ms=row['visible_ms'], release_retry_ms=row['retry_ms'],
                       release_present_ms=row['presentation_gap_ms'])
        if stats:
            timed=[r for r in tables['media'] if r['run']==run['run'] and 'stats_timeouts' in r]
            if timed:
                counts=[r['stats_timeouts'] for r in timed]
                row.update(timeout_windows=sum(x==1 for x in counts),
                           max_timeouts=max(counts), max_skipped=max(r.get('stats_skips',-1) for r in timed))
            if ((case=='stuck' and timed) or
                    (case=='guarded' and (row.get('timeout_windows',0)<10 or
                                           row.get('max_timeouts')!=1 or row.get('max_skipped')!=0))):
                row['issues']=(row['issues']+'|stats_counter').lstrip('|')
        if run['status'] != 'ok' or run.get('route_ok') != 1:
            row['issues'] = (row['issues']+'|incomplete_session').lstrip('|')
        run.update(recovery_case=case, recovery_issues=row['issues'], recovery_ms=row['recovery_ms'],
                   recovery_probes=row['direct_probes'], recovery_allocation=row['relay_probes'],
                   recovery_votes=row['votes'], recovery_route=row['final_route'])
        rows.append(dict(slot=p['slot'],case=case,**row))
    return tables, rows


def write_results(rows, root: Path):
    with (root/'transitions.csv').open('x',encoding='utf8',newline='') as stream:
        w = csv.DictWriter(stream,fieldnames=list(dict.fromkeys(k for row in rows for k in row)),lineterminator='\n')
        w.writeheader()
        w.writerows(rows)
