"""In-memory replay of the local calibration via Opus. No network or audio device."""
import argparse
import csv
import json
from fractions import Fraction
from pathlib import Path
import subprocess

MODULE = Path(__file__).with_suffix('.cjs')
# 1 full, 0 unmatched, ? unusable, - inconclusive match.
CASES = dict(original="111111", delay="111?1?", silent="110111",
             missing="1??111", duplicate="1??111", swapped="??????", gap="?11111")

BOUNDARIES = {'delay': {6: 'missing'}, 'missing': {2: 'missing'}, 'duplicate': {2: 'duplicate'}}
EXCLUSIONS = {'delay': {3: 'span', 5: 'boundary'}, 'missing': {1: 'boundary', 2: 'boundary'},
              'duplicate': {1: 'boundary', 2: 'boundary'}, 'swapped': dict.fromkeys(range(6), 'order'),
              'gap': {0: 'span'}}


def evaluate_control(case, tags, phrases):
    statuses = [BOUNDARIES.get(case, {}).get(i, 'found') for i in range(7)]
    reasons = [EXCLUSIONS.get(case, {}).get(i, 'scored') for i in range(6)]
    for tag in tags:
        if tag['status'] == 'found':
            if (set(tag) != {'status', 'at', 'score'} or
                    type(tag['at']) is not int or not 0 <= tag['at'] <= 400000-1280 or
                    type(tag['score']) is not int or not 650 <= tag['score'] <= 1000):
                raise ValueError('marker values')
        elif tag not in ({'status': 'missing'}, {'status': 'duplicate'}):
            raise ValueError('invalid marker')
    return ([t['status'] for t in tags] == statuses and [q['reason'] for q in phrases] == reasons)


def bridge(payload, *args):
    return subprocess.run(['node', str(MODULE), *args], input=payload,
                          stdout=subprocess.PIPE, timeout=45, check=True).stdout


def loopback(pcm):
    """Match the 48 kHz stereo / 96 kbit/s VOIP format, not a whole WebRTC session."""
    import av
    import numpy as np

    encoder = av.CodecContext.create('libopus', 'w')
    encoder.format, encoder.layout, encoder.sample_rate = 's16', 'stereo', 48000
    encoder.time_base = Fraction(1, 48000)
    encoder.bit_rate, encoder.options = 96000, {'application': 'voip'}
    decoder = av.CodecContext.create('libopus', 'r')
    decoder.format, decoder.layout, decoder.sample_rate = 's16', 'stereo', 48000
    up = av.AudioResampler(format='s16', layout='stereo', rate=48000, frame_size=960)
    raw = np.frombuffer(pcm, dtype='<i2')
    frame = av.AudioFrame.from_ndarray(raw.reshape(1, -1), format='s16', layout='mono')
    frame.sample_rate, frame.time_base, frame.pts = 16000, Fraction(1, 16000), 0
    chunks = up.resample(frame) + up.resample(None)
    packets = [p for chunk in chunks for p in encoder.encode(chunk)] + encoder.encode(None)
    samples = []
    for packet in packets:
        # Rebuild packets from payloads as for a receiver without file metadata.
        for audio in decoder.decode(av.Packet(bytes(packet))):
            if audio.sample_rate != 48000 or audio.layout.name != 'stereo':
                raise ValueError('unexpected decoder format')
            a = audio.to_ndarray().reshape(-1, 2)
            samples.append(a.astype(np.float64).mean(axis=1))
    if not packets or not samples:
        raise ValueError('empty output')
    signal = np.concatenate(samples)
    # The browser tap averages each three consecutive samples.
    signal = signal[:(len(signal)//3)*3].reshape(-1, 3).mean(axis=1)
    if not len(raw) <= len(signal) <= len(raw)+640:
        raise ValueError('unexpected Opus delay')
    return np.rint(signal).astype('<i2').tobytes(), len(packets)


def summary(case, result, packets):
    phrases, tags = result['phrases'], result['tags']
    if (len(phrases) != 6 or len(tags) != 7 or
            [q['cycle'] for q in phrases] != list(range(1,7))):
        raise ValueError('incomplete fixture')
    if type(packets) is not int or packets <= 0:
        raise ValueError('no codec packets')
    controls = evaluate_control(case, tags, phrases)
    observed = ''
    for q in phrases:
        m, u, a = q['matched'], q['unmatched'], q['unknown']
        if q['opportunities'] != 50 or not all(type(x) is int and x >= 0 for x in (m,u,a)) or m+u+a != 50:
            raise ValueError('opportunities')
        if q['reason'] == 'scored' and a == 0:
            if not all(type(q[k]) is int and 0 <= q[k] <= 4 for k in ('head','tail')) or not (
                    q['head']+q['tail'] <= m <= q['head']+q['tail']+42):
                raise ValueError('inconsistent endpoints')
            observed += '1' if m == 50 and q['head'] == q['tail'] == 4 else '0' if u == 50 else '-'
        elif q['reason'] in ('span','order','boundary') and a == 50:
            observed += '?'
        else:
            raise ValueError('unknown status')
    found = [t for t in tags if t['status']=='found']
    return dict(case=case, packets=packets, expected="p"+CASES[case], observed="p"+observed,
                matched=sum(q['matched'] for q in phrases), unmatched=sum(q['unmatched'] for q in phrases),
                unknown=sum(q['unknown'] for q in phrases), markers=len(found),
                min_permille=min((t['score'] for t in found),default=None),
                reasons=' '.join(q['reason'] for q in phrases), passed=int(controls and observed == CASES[case]))


def run(raw):
    if len(raw) != 98344:
        raise ValueError('calibration length')
    for case in CASES:
        output, packets = loopback(bridge(raw, 'fixture', case))
        yield summary(case, json.loads(bridge(raw+output, 'score')), packets)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('calibration', type=Path)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    with args.report.open('x', encoding='utf-8', newline='') as stream:
        writer = None
        passed = 0
        for row in run(args.calibration.read_bytes()):
            if writer is None:
                writer = csv.DictWriter(stream, fieldnames=list(row), lineterminator='\n')
                writer.writeheader()
            writer.writerow(row)
            stream.flush()
            passed += row['passed']
        print(f'{passed}/{len(CASES)}')
        if passed != len(CASES):
            raise SystemExit(1)


if __name__ == '__main__':
    main()
