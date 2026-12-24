"""Check the full connection sequence, not just the last ICE selection."""
import csv
import hashlib
import json
from pathlib import Path

from rtc_voice_experiment import audit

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
    if case not in CASES:
        raise ValueError('Unknown test case')
    issues = []
    direct = case == 'direct'
    fields = dict(media_attempts=0, direct_probes=0, relay_probes=0, votes=0,
                  first_tcp_ms=None, decision_ms=None, recovery_ms=None, wait_ms=None,
                  spacing_ms=None, max_probe_ms=None, final_route=None)
    def finish():
        return {**fields, 'issues': '|'.join(dict.fromkeys(issues))}

    if (not isinstance(events, list) or not 3 <= len(events) <= 20 or
            not all(isinstance(e, dict) and type(e.get('probe')) is bool
                    and type(e.get('tier')) is int and 1 <= e['tier'] <= 3 for e in events)
            or not ordered(*(e.get('ms') for e in events))):
        issues.append('missing_or_invalid')
        return finish()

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
    fields['max_probe_ms'] = max(durations)
    fields['spacing_ms'] = times[1]-times[0]
    # Timestamps below are at setLocalDescription after createOffer, not
    # controller entry. Account for the different scheduling at those stages.
    if not 29_500 <= fields['spacing_ms'] <= 60_500:
        issues.append('probe_interval')
    return finish()


def verify(source, slots):
    """Pin the injected harness independently of the existing voice scripts."""
    if any(p.get('case') not in CASES for p in slots):
        raise ValueError('Unknown route trial')
    tables = audit(source, slots, 'WLAN')
    digest = hashlib.sha256((source/'sealed/rtc_relay_upgrade.cjs').read_bytes()).hexdigest()
    port = hashlib.sha256((source/'port.cjs').read_bytes()).hexdigest()
    records = [json.loads(x) for x in (source/'ab.jsonl').read_bytes().splitlines()]
    rows = []
    for w, p, run in zip(records, slots, tables['runs'], strict=True):
        case = p['case']
        if ((w['variant'], w['mode']) != CASES[case][:2] or w.get('case') != case or
                w.get('relay_probe') != digest or p.get('relay_probe') != digest or
                w.get('harness') != port or p.get('harness') != port):
            raise ValueError('Unregistered transition or injection script')
        partial = source/(run['run']+'.partial')
        events = w.get('result', {}).get('eventTrace')
        if not events and partial.is_file():
            events = json.loads(partial.read_bytes()).get('events')
        row = inspect_trace(events, case)
        if run['status'] != 'ok' or run.get('route_ok') != 1:
            row['issues'] = (row['issues']+'|incomplete_session').lstrip('|')
        run.update(recovery_case=case, recovery_issues=row['issues'], recovery_ms=row['recovery_ms'],
                   recovery_probes=row['direct_probes'], recovery_allocation=row['relay_probes'],
                   recovery_votes=row['votes'], recovery_route=row['final_route'])
        rows.append(dict(slot=p['slot'],case=case,**row))
    return tables, rows


def write_results(rows, root: Path):
    with (root/'transitions.csv').open('x',encoding='utf8',newline='') as stream:
        w = csv.DictWriter(stream,fieldnames=list(rows[0]),lineterminator='\n')
        w.writeheader()
        w.writerows(rows)
