"""Run a paired CPU thread-count screen on the offline lab's fixed windows."""
import argparse
import asyncio
import json
from pathlib import Path
from time import perf_counter

import numpy as np

from local_media import PoseWorker
from pose_context_screen import inputs, result_shapes
from server_pose_stream import BLOCK, FOLLOWING, RIGHT

ORDER = (2, 4, 4, 2, 2, 4, 4, 2)


def windows(clips, *, reverse):
    for index in (reversed(range(len(clips))) if reverse else range(len(clips))):
        pcm = clips[index]
        # Only the first two windows, before the context slides past sample zero.
        # Use the full utterance as a separate third load.
        yield index, 'first', pcm[:2*(BLOCK+RIGHT)]
        yield index, 'second', pcm[:2*(2*BLOCK+FOLLOWING)]
        yield index, 'full', pcm


async def screen(root, clips, *, allocate=PoseWorker.start):
    if not clips or any(len(clip) <= 2*(2*BLOCK+FOLLOWING) for clip in clips):
        raise ValueError('Need distinct window lengths above 2.8 seconds')
    refs = {}
    rows = []
    for trial, threads in enumerate(ORDER):
        worker = await allocate(root, cpu_threads=threads)
        try:
            warm = await worker.predict(clips[0])
            result_shapes(warm, len(clips[0])//2)
            for index, span, pcm in windows(clips, reverse=trial >= 4):
                start = perf_counter()
                response = await worker.predict(pcm)
                elapsed = (perf_counter() - start) * 1000
                shapes = result_shapes(response, len(pcm)//2)
                reference = refs.setdefault((index, span), shapes)
                delta = np.abs(reference - shapes)
                rows.append(dict(trial=trial, arm="A" if threads == 2 else "B", threads=threads,
                                 clip=index, span=span, samples=len(pcm)//2, frames=len(shapes),
                                 cpu_ms=response["elapsed_ms"], roundtrip_ms=round(elapsed, 2),
                                 loaded_ms=worker.info["loaded_ms"], warm_ms=warm["elapsed_ms"],
                                 mouth_mae=round(float(delta[:, 0].mean()), 6),
                                 mouth_max=round(float(delta[:, 0].max()), 6),
                                 smile_mae=round(float(delta[:, 1].mean()), 6),
                                 smile_max=round(float(delta[:, 1].max()), 6)))
        finally:
            await worker.close()
        if worker.readers or worker.process.returncode != 0 or worker.sent != 1+len(clips)*3:
            raise RuntimeError('Incomplete trial or worker shutdown')
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--synthetic', type=Path, nargs='+', default=[])
    args = parser.parse_args()
    print(json.dumps(asyncio.run(screen(args.root, inputs(args.synthetic))), allow_nan=False))
