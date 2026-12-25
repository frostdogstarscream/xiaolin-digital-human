"""Render the sanitized RTC data as a standalone, local-only HTML trace."""
import csv
import gzip
import json
from pathlib import Path
import sys
from rtc_freeze_windows import label


def attach_display(data, path):
    """Recheck all displayed timing metrics against accepted numeric traces."""
    from rtc_display_audit import measure
    expected={k for k,r in data.items() if r["row"].get("display_result") in ("measured","partial")}
    seen=set()
    with gzip.open(path,"rt",encoding="utf8") as source:
        for line in source:
            record=json.loads(line)
            run=record["run"]
            if run in seen or run not in expected:
                raise ValueError("Unexpected display timeline")
            seen.add(run)
            rec=data[run]
            frames=[dict(frame=n,presentation_ms=t) for n,t,*_ in rec["frames"]]
            trace=dict(frames=record["frames"],refresh=record["refresh"],version=1,
                       attached=True,overflow=0,hidden=0,errors=0)
            result,events=measure(trace,frames)
            if any(str(v)!=str(rec["row"].get("display_"+k)) for k,v in result.items()):
                raise ValueError("Display counters do not match timeline")
            rec["display"]={e["frame"]:[e[k] for k in
                            ("step","rtp_steps","callback_us","refresh_gap_us","dropped")]
                            for e in events}
    if seen!=expected:
        raise ValueError("Missing playback timeline")


def attach_clocks(data,path):
    reasons={'','unmatched','no_video_source','uncertain_display','no_bracket','wide_bracket'}
    with gzip.open(path,'rt',encoding='utf8') as source:
        for line in source:
            r=json.loads(line)
            rec=data[r["run"]]
            if rec["row"].get("clock_result") not in ("observed","sparse"):
                raise ValueError("Unexpected clock trace")
            by_frame=rec.setdefault("clock",{})
            key=f"{int(r['frame'])}-{int(r['presentation_ms'])}"
            values=[r.get('clock_difference_ms'),r.get('video_unit'),r.get('audio_span_ms')]
            if (key in by_frame or r['reason'] not in reasons or
                    (values[0] is None)!=bool(r['reason']) or type(values[1]) is not int or
                    not 0<=values[1]<6000 or len(by_frame)>=6000 or
                    any(v is not None and (type(v) not in (float,int) or not abs(v)<120000) for v in values)):
                raise ValueError("Invalid clock frame")
            by_frame[key]=values+[r["reason"]]
    for rec in data.values():
        row=rec['row']
        if row.get('clock_result') in ('observed','sparse'):
            values=list(rec.get('clock',{}).values())
            if (len(values)!=int(row['clock_measured']) or
                    sum(v[0] is not None for v in values)!=int(row['clock_joined'])):
                raise ValueError("Missing media clock frames")


def attach_resources(data,root):
    from rtc_standby_probe import SAMPLE_FIELDS, decode_sample
    from rtc_standby_summary import stats
    for record in data.values():
        slot=record['row'].get('slot','')
        # A row from an imported trial is not an arbitrary file name.
        if not slot.isascii() or not slot.isalnum():
            continue
        folder=root/(slot+'-resources')
        if not folder.is_dir():
            continue
        rows=[]
        with (folder/'resources.csv').open(encoding='utf8',newline='') as handle:
            table=csv.DictReader(handle)
            if tuple(table.fieldnames or ())!=SAMPLE_FIELDS:
                raise ValueError('Unexpected resource fields')
            for raw in table:
                if len(rows)>=512 or None in raw or None in raw.values():
                    raise ValueError('Invalid resource record')
                row={k:json.loads(v) for k,v in raw.items() if v!=''}
                rows.append(decode_sample(json.dumps(row),rows[-1]['elapsed_ms'] if rows else -1))
        totals=stats(rows)
        if json.loads((folder/'resource-summary.json').read_bytes())!=totals:
            raise ValueError('Resource summary does not match the samples')
        record['resources']=rows


def export(root, dest):
    def table(kind):
        with (root / f'avatar-engine-rtc-{kind}.csv').open(encoding='utf-8-sig', newline='') as f:
            return list(csv.DictReader(f))

    data = {r['run']: dict(row=r, media=[], frames=[], tcp=[], relay=[]) for r in table('runs')}
    for name in ['media', 'frames']:
        with gzip.open(root / f'{name}.jsonl.gz', 'rt', encoding='utf8') as source:
            for line in source:
                r = json.loads(line)
                target = data[r.pop('run')][name]
                if name == 'frames':
                    target.append([r.get(k) for k in
                                   ('frame','presentation_ms','present_gap_ms','receive_gap_ms','decode_ms','skipped',
                                    'display_ms','received_ms')])
                else:
                    coincidence = label(r)
                    if coincidence:
                        r['freeze_observation'] = coincidence
                    target.append(r)
    attach_resources(data,root)
    if any(r['row'].get('display_result') in ('measured','partial') for r in data.values()):
        attach_display(data,root/'display.jsonl.gz')
    if (root/'clocks.jsonl.gz').is_file():
        attach_clocks(data,root/'clocks.jsonl.gz')
    for r in table('tcp'):
        data[r['run']]['tcp'].append(r)
    if (root/'avatar-engine-rtc-relay.csv').is_file():
        for r in table('relay'):
            data[r['run']]['relay'].append(r)
    if (root/'avatar-engine-rtc-receiver.csv').is_file():
        attrs='evidence scheduler_overlap_ms rx_packets rx_kbps prior_kbps coverage_ms'.split()
        for r in table('receiver'):
            by_stamp=data[r['run']].setdefault('reception',{})
            stamp=f"{int(r['frame'])}-{int(r['presentation_ms'])}"
            if stamp in by_stamp:
                raise ValueError('Duplicate client frame in one session')
            by_stamp[stamp]={k:r[k] for k in attrs if r.get(k)}
    # Keep browser, server, route and interruption counters independent.
    # A skipped request must never shift a later sound to the previous turn.
    for kind, columns in {
        'checks': 'reason min_observations complete_summary split_count',
        'turns': 'turn firstMs asrMs modelMs renderMs browserMs',
        'interrupt': 'interruption start_to_notice_ms residual_ms follow_delay_ms follow_first_ms',
        'idle': 'interval seconds decoded freezes dropped lost',
        'allocation-samples': ('index elapsed_ms sample_ms anon_kib file_kib traced_bytes '
                               'overhead_bytes site_count threads'),
        'events': 'attempt selected tier probe ms frameMs failureMs closedMs',
        'voice': ('server_index requests pcm_arrival_ms playback stop_to_play_ms browser tail_to_reply_ms '
                  'endpoint_path endpoint_holds endpoint_resumes endpoint_release_ms endpoint_probe_start_ms '
                  'endpoint_expired endpoint_late_resumes endpoint_probe_peak_ms endpoint_hold_peak_ms '
                  'endpoint_unfinished endpoint_pending_peak_ms endpoint_timed_out endpoint_failed '
                  'endpoint_grace_entries endpoint_grace_peak_ms endpoint_grace_holds endpoint_grace_normal '
                  'endpoint_grace_resumes endpoint_grace_pending endpoint_grace_other'),
        'wake': 'sample playMs firstMs secondMs doneMs checkedMs countAtCheck',
    }.items():
        if (root/f'avatar-engine-rtc-{kind}.csv').is_file():
            for r in table(kind):
                selected = {k:r[k] for k in columns.split() if r.get(k)}
                if selected:
                    data[r['run']].setdefault(kind, []).append(selected)
    for r in table('windows'):
        sample = data[r['run']]['media'][int(r['window'])-1]
        assert str(sample['time_ms']) == r['time_ms']
        sample['why'] = r['reasons']
    template = Path(__file__).with_suffix('.html').read_text(encoding='utf8')
    body = json.dumps(list(data.values()), ensure_ascii=True, separators=(',', ':')).replace('<', r'\u003c')
    dest.write_text(template.replace('/*OBSERVATIONS*/[]', body), encoding='utf8')


if __name__ == '__main__':
    export(Path(sys.argv[1]), Path(sys.argv[2]))
