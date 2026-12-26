"""Screen the first LiteAvatar block on explicitly supplied synthetic audio.

No role assets, provider, renderer, stored pose coefficients or network.
Use in the offline lab with the same CPU model as the dual media rehearsal.
"""
import argparse
import asyncio
import json
import math
from pathlib import Path

import numpy as np

from local_media import LITE, PoseWorker
from server_pose_stream import BLOCK, RIGHT
from server_pose_rehearsal import diagnostic_pcm


CONTEXT = tuple(range(1200, 399, -100))
FIRST = BLOCK * LITE.fps // LITE.sample_rate


def inputs(synthetic):
    pulse = diagnostic_pcm()
    reverse = np.frombuffer(pulse, '<i2')[::-1].tobytes()
    samples = [pulse, reverse, pulse*2, reverse*2]
    for path in synthetic:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 7*32000:
            raise ValueError('Expected a short local fixture')
        samples.append(path.read_bytes())
    if len(samples) != len(set(samples)):
        raise ValueError('Duplicate synthetic fixture')
    for raw in samples:
        if not 2*(BLOCK+RIGHT) < len(raw) <= 7*32000 or len(raw)%2 or not any(raw):
            raise ValueError('Use synthetic PCM16 mono, over 2.4 and at most 7 seconds')
    return samples


def result_shapes(result, samples):
    data = np.asarray(result['frames'], dtype=np.float64)
    if (data.shape != (math.ceil(samples*LITE.fps/LITE.sample_rate), 32)
            or not np.isfinite(data).all() or data.shape[0] < FIRST
            or not math.isfinite(result['elapsed_ms']) or result['elapsed_ms'] < 0):
        raise ValueError('Unusable CPU estimate')
    return np.minimum(1., np.hypot(data[:, [24,14]], data[:, [25,15]]))


def compare(first, whole):
    if (first.shape != (FIRST, 2) or whole.ndim != 2 or whole.shape[0] <= FIRST or
            whole.shape[1] != 2 or not np.isfinite(first).all() or not np.isfinite(whole).all()):
        raise ValueError('Expected two signals and a full reference')
    row = {}
    for i, name in enumerate(('mouth', 'smile')):
        ref = whole[:FIRST, i]
        delta = np.abs(first[:, i]-ref)
        row[name+'_mae'] = round(float(np.mean(delta)), 6)
        row[name+'_p95'] = round(float(np.percentile(delta, 95)), 6)
        row[name+'_max'] = round(float(np.max(delta)), 6)
        row[name+'_boundary'] = round(float(delta[-1]), 6)
        row[name+'_corr'] = (round(float(np.corrcoef(first[:, i], ref)[0, 1]), 6)
                             if min(np.ptp(first[:, i]), np.ptp(ref)) > 1e-6 else None)
    return row


async def screen(worker, clips):
    rows = []
    # Full references are regenerated for each pass. Do not reuse a model
    # output from a different turn merely because the input happens to match.
    for repeat in (0, 1):
        for index in (range(len(clips)) if not repeat else reversed(range(len(clips)))):
            raw = clips[index]
            reference = result_shapes(await worker.predict(raw), len(raw)//2)
            for context in (CONTEXT if not repeat else reversed(CONTEXT)):
                count = BLOCK + LITE.sample_rate*context//1000
                test = await worker.predict(raw[:2*count])
                values = result_shapes(test, count)
                row = compare(values[:FIRST], reference)
                rows.append(dict(clip=index, repeat=repeat, samples=len(raw)//2,
                                 context_ms=context, input_samples=count, cpu_ms=test['elapsed_ms'], **row))
    return rows


async def main(root, synthetic):
    clips = inputs(synthetic)
    worker = await PoseWorker.start(root)
    try:
        rows = await screen(worker, clips)
    finally:
        await worker.close()
    if worker.readers or worker.process.returncode != 0 or worker.sent != 2*len(clips)*(len(CONTEXT)+1):
        raise RuntimeError('Incomplete CPU trial or worker shutdown')
    return dict(sent=worker.sent, rows=rows)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('root', type=Path)
    p.add_argument('--synthetic', type=Path, nargs='+', default=[])
    args = p.parse_args()
    print(json.dumps(asyncio.run(main(args.root, args.synthetic)), allow_nan=False))
