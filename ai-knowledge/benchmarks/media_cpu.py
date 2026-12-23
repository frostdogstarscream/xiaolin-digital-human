"""Local 20ms scheduling and CPU frame conversion probe. No GPU model, encoder or network."""
import asyncio
import json
import queue
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np

from dispatch import host, stats
from gateway50 import XiaolinPlayer


async def sample(g, with_load):
    player = SimpleNamespace(video=SimpleNamespace(_queue=queue.Queue()))
    image = np.zeros((1920,1080,3),dtype=np.uint8)
    image.flags.writeable = False
    s = g.owner
    g.router.embed = AsyncMock(return_value=("test",[1.,0.]))
    await s.refresh_lookups("xiaolin")
    turn = s.begin_turn("sample")
    turn["completed"] = True
    pending = []
    stamps = []

    def convert():
        XiaolinPlayer.push_video(player,image)
        frame,_ = player.video._queue.get_nowait()
        if (frame.width,frame.height,frame.format.name)!=(1080,1920,"yuv420p"):
            raise ValueError("invalid frame")
        return time.perf_counter()

    for _ in range(10):
        await asyncio.to_thread(convert)
    start = time.perf_counter()
    for i in range(300):
        await asyncio.sleep(max(0,start+i*.020-time.perf_counter()))
        if with_load and i % 50 == 0:
            pending.append(asyncio.create_task(g.router.add_knowledge(
                "bench","doc","x"*11000,"xiaolin",session=s)))
            for j in range(30):
                src = dict(turn,id=f"{turn['id']}-{i}-{j}")
                pending.append(asyncio.create_task(g.router.remember(src,"answer")))
        stamps.append(await asyncio.to_thread(convert))
    results = await asyncio.gather(*pending)
    gaps = [(b-a)*1000 for a,b in zip(stamps,stamps[1:])]
    counts = g.router.store.summary("bench")["counts"]
    if with_load and (counts != {"knowledge":102,"memory":180}
                      or (g.router.knowledge_bridge and results.count("saved") != 180)):
        raise RuntimeError("incomplete load")
    return dict(frames=len(stamps), fps=round((len(stamps)-1)/(stamps[-1]-stamps[0]),3),
                gap_ms=stats(gaps), over80=sum(g>80 for g in gaps), counts=counts)


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        groups = {}
        order = [("legacy",False),("sdk",False),("legacy",True),("sdk",True)]
        for i,(backend,load) in enumerate(order+order[::-1]):
            label = f"{i//4+1}_{backend}_{'load' if load else 'idle'}"
            g = host(Path(tmp)/label,backend=="sdk")
            try:
                groups[label] = await sample(g,load)
            finally:
                if g.router.knowledge_bridge:
                    await g.router.knowledge_bridge.sdk.close()
        print(json.dumps(groups,indent=2))


if __name__ == "__main__":
    asyncio.run(main())
