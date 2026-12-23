"""Two isolated containers share only the time schedule, no audio or production devices."""
import json
import math
import sys
import time
from pathlib import Path


def stats(values):
    return {str(p):round(sorted(values)[math.ceil(p*len(values)/100)-1],3) for p in [50,95,99,100]}


def frames(start):
    import av
    import cv2
    import numpy as np
    cv2.setNumThreads(1)
    image = np.zeros((1920,1080,3),dtype=np.uint8)
    def convert():
        yuv = cv2.cvtColor(image,cv2.COLOR_BGR2YUV_I420)
        frame = av.VideoFrame.from_numpy_buffer(yuv,format="yuv420p")
        if frame.width!=1080 or frame.height!=1920:
            raise ValueError()
    for _ in range(10):
        convert()
    if time.monotonic()>=start:
        raise TimeoutError("Late frame process")
    groups = []
    for group in range(4):
        times = []
        for i in range(300):
            time.sleep(max(0,start+group*6+i*.020-time.monotonic()))
            convert()
            times.append(time.monotonic())
        gaps = [(b-a)*1000 for a,b in zip(times,times[1:])]
        groups.append(dict(fps=round(299/(times[-1]-times[0]),3),gap=stats(gaps),
                           over80=sum(x>80 for x in gaps)))
    print(json.dumps(groups))


async def queries(start):
    from m3_lab import LocalModel, ROOT, BGE, CROSS, CASES, HybridSearch, PostgresKnowledge, identity, options
    reader = await PostgresKnowledge.connect(**options("m2_app"))
    try:
        model=LocalModel(ROOT/"models",BGE)
        service=HybridSearch(reader,model,LocalModel(ROOT/"models",CROSS),rank_timeout=.20)
        questions=[q for _,*qs in CASES for q in qs]
        tenant=json.loads(Path("tenant.json").read_bytes())["tenant"]
        if time.monotonic()>=start:
            raise TimeoutError("Late client")
        measurements=[]
        for group in [1,2]:
            times=[]
            applied=0
            for i in range(24):
                await asyncio.sleep(max(0,start+group*6+i*.25-time.monotonic()))
                result=await service.search(identity(tenant),questions[i],use_cache=False,rerank=True)
                if result.status!="ok" or result.embedding_calls!=1:
                    raise RuntimeError(result.status)
                applied+=result.coverage.get("rerank")=="applied"
                times.append(result.elapsed_ms)
            measurements.append(dict(ms=stats(times),applied=applied,end_ms=round(
                1000*(time.monotonic()-start-(group+1)*6),2)))
        print(json.dumps(measurements))
    finally:
        await reader.close()


if __name__=="__main__":
    import asyncio
    start=float(sys.argv[2])
    if sys.argv[1]=="frames":
        frames(start)
    else:
        asyncio.run(queries(start))
