"""Offline cost of retaining the first standby packets until path evidence arrives.

Only timing summaries and deterministic packet ordinals are consumed. No
microphone, model or network path. Use the real segmentation class, with no
keyword recognition. Treat a successfully delimited clip as just that.
"""
import argparse
import csv
from functools import lru_cache
from hashlib import sha256
import importlib.util
from pathlib import Path
import struct

GATEWAY = Path(__file__).resolve().parents[3]/'avatar-2d/experiments/qwen-realtime-v2'
PERIODS = (20, 40, 100)
# Two separate artificial utterances. The first contains a 230 ms pause.
MARKS = ((25, 405, 6700), (635, 805, -6700), (1975, 2315, 5300))
DURATION = 3400
DEADLINE = 400
FIELDS = ('device', 'position', 'packet_ms', 'proof_proxy_ms', 'period_pct',
          'delivered', 'max_queued_ms', 'min_spacing_ms', 'first_packet_lag_ms',
          'caught_up_ms', 'clips', 'exact_clips', 'first_clip_lag_ms', 'second_clip_lag_ms')


@lru_cache(maxsize=1)
def buffer_type():
    spec = importlib.util.spec_from_file_location('entry_wake_gate', GATEWAY/'wake_gate.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.WakeBuffer


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


@lru_cache(maxsize=3)
def packets(ms):
    check(type(ms) is int and ms in PERIODS, 'packet length')
    # Fixed level markers are generated locally and never written to the report.
    data = bytearray(DURATION*32)
    for begin, end, level in MARKS:
        data[begin*32:end*32] = struct.pack('<h', level)*((end-begin)*16)
    return tuple(bytes(data[i:i+32*ms]) for i in range(0, len(data), 32*ms))


def timing(ms, evidence, period, *, revoke=None):
    """Return (ordinal, capture end, delivery time) with no reordering or burst.

    The proof time is exogenous. This idealized schedule assumes every
    subsequent ownership and progress check succeeds until optional revoke.
    """
    check(type(ms) is int and ms in PERIODS, 'packet length')
    check(type(period) is int and period in (80, 90, 100), 'period')
    check(type(evidence) is int and evidence >= 0, 'evidence')
    check(revoke is None or type(revoke) is int and revoke >= 0, 'revocation')
    if evidence > DEADLINE:
        return []
    spacing = ms*period//100
    last = -spacing
    output = []
    for k, capture in enumerate(range(ms, DURATION+1, ms)):
        due = max(capture, evidence, last + spacing)
        if revoke is not None and due >= revoke:
            break
        output.append((k, capture, due))
        last = due
    return output


def segment(ms, records):
    """Use only packet indices. Never ingest audio from the caller."""
    source = packets(ms)
    gate = buffer_type()()
    results = []
    previous = -1
    for n, row in enumerate(records):
        k, capture, delivered = row
        check(all(type(x) is int for x in row) and n == k and 0 <= n < len(source)
              and 0 <= capture <= delivered and previous < delivered, 'delivery')
        content = gate.feed(source[k])
        if content:
            results.append((delivered, content))
        previous = delivered
    return results


def replay(ms, evidence, period):
    schedule = timing(ms, evidence, period)
    control = segment(ms, timing(ms, 0, 100))
    check(len(control) == 2, 'reference')
    measured = segment(ms, schedule)
    exact = [sample[1] for sample in measured] == [sample[1] for sample in control]
    result = dict(packet_ms=ms, proof_proxy_ms=evidence, period_pct=period,
                  delivered=len(schedule), clips=len(measured), exact_clips=int(exact))
    if not schedule:
        return result
    # Count an arriving packet before the first release on a tied timestamp.
    # In the capture path, no new PCM is sent before it has actually arrived.
    depth = max(min(len(schedule), t//ms)-i for i, (_, _, t) in enumerate(schedule))
    result.update(max_queued_ms=depth*ms, first_packet_lag_ms=schedule[0][2]-ms,
                  min_spacing_ms=min(b[2]-a[2] for a, b in zip(schedule, schedule[1:])),
                  caught_up_ms=next((t for _, c, t in schedule if c == t), None))
    check(depth*ms <= DEADLINE and result['min_spacing_ms'] >= ms*period//100, 'bound')
    if exact:
        result.update(first_clip_lag_ms=measured[0][0]-control[0][0],
                      second_clip_lag_ms=measured[1][0]-control[1][0])
    return result


def group(path):
    check(sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest() == '8b859c10e26395f4a5986dac7374c384110ed3595f23581329e4798132ebaa34', 'B4.164 record')
    with path.open(encoding='utf8') as stream:
        source = list(csv.DictReader(stream))
    rows = [r for r in source if r['group'] == 'main' and r['arm'] == 'B']
    check(len(rows) == 12, 'timings')
    for row in rows:
        ms, proxy = int(row['packet_ms']), int(row['firstAt'])
        check(row['device'] in ('edge', 'dev') and 225 <= proxy <= 525, 'input')
        for pct in (100, 90, 80):
            yield dict(device=row['device'], position=int(row['position']), **replay(ms, proxy, pct))


def export(source, output):
    rows = list(group(source))
    with output.open('x', encoding='utf8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    return rows


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    export(args.source, args.output)
