"""Measure cancelled pose requests against a real CPU worker using generated PCM only."""
import argparse
import asyncio
import json
import math
from pathlib import Path

from local_media import PoseWorker
from server_pose_rehearsal import diagnostic_pcm, require


async def scenario(worker, queued, number):
    loop = asyncio.get_running_loop()
    pcm = diagnostic_pcm()
    fresh = pcm[:38400]
    old = pcm[:51200]
    sent = worker.sent
    first = asyncio.create_task(worker.predict(pcm))
    while worker.sent == sent:
        if first.done():
            first.result()
            raise RuntimeError("Worker did not send")
        await asyncio.sleep(0)
    if queued:
        cancel = asyncio.create_task(worker.predict(old))
        while len(worker.readers) < 2 and not cancel.done() and not first.done():
            await asyncio.sleep(0)
        require(worker.sent == sent+1 and not first.done() and not cancel.done(),
                "Cancellation missed the queued request")
    else:
        cancel = first
        require(not first.done(), "Cancellation missed the active request")
    cancel.cancel()
    try:
        await cancel
        raise RuntimeError("Unexpected completion")
    except asyncio.CancelledError:
        pass
    start = loop.time()
    follow_up = await worker.predict(fresh)
    elapsed = round(1000*(loop.time()-start), 2)
    if queued:
        active = await first
        require(active["count"] == math.ceil(len(pcm)*30/32000), "Previous output mismatch")
    require(follow_up["count"] == 36 and not worker.readers and not worker.closed,
            "Follow-up mismatch or failed drain")
    return dict(round=number, cancelled="queued" if queued else "active",
                writes=worker.sent-sent, follow_up_frames=follow_up["count"],
                follow_up_ms=elapsed, own_inference_ms=follow_up["elapsed_ms"])


async def run(root, rounds, *, worker_type=PoseWorker):
    worker = await worker_type.start(root)
    rows = []
    try:
        await worker.predict(diagnostic_pcm())
        for i in range(rounds):
            for queued in ((True, False) if i % 2 == 0 else (False, True)):
                rows.append(await asyncio.wait_for(scenario(worker, queued, i), 15))
    finally:
        await worker.close()
    require(worker.closed and not worker.readers and worker.process.returncode == 0, "worker exit")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--rounds", type=int, choices=range(1, 13), default=6)
    args = parser.parse_args()
    result = asyncio.run(run(args.workspace, args.rounds))
    print(json.dumps(result, allow_nan=False))
    if any(row["writes"] != 2 for row in result):
        raise SystemExit(1)
