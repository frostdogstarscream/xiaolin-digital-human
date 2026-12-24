"""Render the sanitized RTC data as a standalone, local-only HTML trace."""
import csv
import gzip
import json
from pathlib import Path
import sys
from rtc_freeze_windows import label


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
