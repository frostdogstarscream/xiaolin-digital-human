"""Reproduce the exact original strict clock verdict from relative unit numbers."""
import rtc_clock_readings as grid
import rtc_media_clock as paired
import rtc_speech_audit as speech
import rtc_history_audit as history
import rtc_repair_audit as repair
from rtc_clock_order import inspect_audio
from rtc_lab_audit import require, write_csv
from rtc_repair_series import specification
from rtc_start_queue_audit import markers

RECIPE = '8fdc9f83f1095f1dd6760cd84a1aa71e8ea7ae4f5d2f24f880c2af1c26e4ac8b'


def review(data):
    received, state = grid.restore(data['clock_readings'])
    last = data['sender'][-1]
    for kind in paired.KINDS:
        key = 'clock_' + kind + '_units'
        require(0 <= state[key] - last[key] <= 100, 'clock final count')
    frames = [dict(frame=n, presentation_ms=p, display_ms=t) for n,p,t,*_ in data['frames']]
    try:
        joined = paired.join(received, [state], frames)
        result = paired.metrics(joined, len(frames))
    except ValueError as error:
        require('joined' not in data, 'unexpected joins')
        result = dict(clock_result='invalid', reason=str(error)[:32])
    else:
        require(joined == data['joined'], 'clock pair mismatch')
    require(result == data['metrics'], 'clock result mismatch')
    faults = inspect_audio(received['audio'], dict(audio=0), state['clock_audio_units'])
    issue = result.get('reason', '')
    if issue in ('', 'audio_order'):
        require(bool(faults) == (issue == 'audio_order'), 'order check mismatch')
    stats = dict(grid_audio=len(received['audio']), grid_video=len(received['video']),
                 grid_defects=len(faults), grid_issue=issue)
    for kind in ('unit_repeat', 'unit_reverse', 'source_tie', 'source_reverse', 'read_reverse'):
        stats[kind] = sum(kind in event['reason'].split('+') for event in faults)
    return stats, faults


def summary(data, item):
    checked = speech.summary(data, grid.source(item))
    checked.update(review(data)[0])
    return checked


def control_ok(row):
    # Require observed clock and clean direct controls before the main series.
    return (speech.control_ok(row) and row.get('grid_defects') == 0 and not row.get('grid_issue')
            and (row.get('arm') == 'A' or abs(row['tap_drift_ms']) <= 80))


def audit(root, dest):
    runs, records = repair.evidence(root, grid.plan(), recipe=RECIPE,
            components=specification('readings')[1], reviewer=summary)
    defects, phrases, parts = [], [], []
    for row in runs:
        slot = row['slot']
        if slot not in records:
            continue
        record = records[slot]
        row.update(markers(record))
        if row['state'] in ('measured', 'partial'):
            defects.extend(dict(slot=slot, **q) for q in review(record['data'])[1])
            if row['arm'] == 'B':
                _, per, windows = speech.decode(record['data']['decoded'], row['phrase'] == 'masked')
                phrases.extend(dict(slot=slot, **q) for q in per)
                parts.extend(dict(slot=slot, **q) for q in windows)
        if row['group'] == '0':
            row['control_ok'] = int(control_ok(row))
    pos = len(grid.PROBES)
    if len(records) > pos:
        require(all(control_ok(x) for x in runs[:pos]), 'failed cadence control')
    runs, pairs = repair.export_tables(runs, records, dest, probe_count=pos, extra=history.COUNTS)
    if defects:
        write_csv(dest/'defects.csv', defects)
    if phrases:
        write_csv(dest/'phrases.csv', phrases)
        write_csv(dest/'fragments.csv', parts)
    return runs, pairs


if __name__ == '__main__':
    from argparse import ArgumentParser
    from pathlib import Path
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('dest', type=Path)
    args = parser.parse_args()
    rows, comparisons = audit(args.root, args.dest)
    print('measured', sum(r['state'] == 'measured' for r in rows), len(rows))
    print('paired', sum(q['state'] == 'paired' for q in comparisons), len(comparisons))
