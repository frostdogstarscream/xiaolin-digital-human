"""Describe WLAN counter deltas not covered by direct browser audio/video payloads.

Adapter counters encompass the benchmark, its setup/teardown and unrelated traffic.
They do not isolate other applications or identify a cause of impairment.
"""
import csv
import json
import math
from pathlib import Path
import re


def measure(row,attempt):
    result=attempt.get("result") or {}
    if (row["run"]!=attempt["key"]+"-"+attempt["mode"] or not re.fullmatch("[A-Z][0-9]{2}",row["slot"])
            or not re.fullmatch("[a-f0-9]{12}",attempt["key"])
            or any(row.get(k)!=attempt.get(key) for k,key in (("mode","mode"),("build","build"),
                                                              ("config","variant")))):
        raise ValueError("Misaligned source")
    base=dict(slot=row["slot"],elapsed_s=None,adapter_bytes=None,media_bytes=None,
              residual_bytes=None,residual_mbps=None,adapter_mbps=None,media_mbps=None)
    if not result or attempt.get("returncode")!=0 or row.get("status")!="ok":
        return dict(base,outcome="incomplete")
    if (row["mode"]!="ordinary" or row.get("route_ok")!=1 or row.get("peer_stable")!=1
            or row.get("ice")!="prflx" or row.get("relay") or row.get("protocol")!="udp"
            or attempt.get("route")!=[12,12] or row.get("route_before")!=12 or row.get("route_after")!=12
            or attempt.get("parallel") is not False or attempt.get("entry")!=6445):
        return dict(base,outcome="outside_direct")
    elapsed=attempt.get("elapsed")
    adapter=(attempt.get("nic") or {}).get("WLAN")
    video,audio=result.get("videoBytes"),result.get("audioBytes")
    seconds=result.get("seconds")
    if (type(elapsed) not in (int,float) or not math.isfinite(elapsed) or elapsed<=0
            or any(type(n) is not int or n<=0 for n in (video,audio,adapter,seconds))
            or seconds>elapsed+.5 or (video,audio,adapter)!=(row.get("video_bytes"),
                row.get("audio_bytes"),row.get("rx_bytes"))):
        return dict(base,outcome="missing")
    excess=adapter-video-audio
    base.update(elapsed_s=elapsed,adapter_bytes=adapter,media_bytes=video+audio,residual_bytes=excess)
    if excess<0:
        return dict(base,outcome="counter_mismatch")
    def mbps(size):
        return round(size*8e-6/elapsed,4)
    return dict(base,residual_mbps=mbps(excess),adapter_mbps=mbps(adapter),
                media_mbps=mbps(video+audio),outcome="measured")


def export(source,tables,destination):
    attempts=[json.loads(line) for line in (Path(source)/"ab.jsonl").read_bytes().splitlines()]
    if not attempts or len({w["key"] for w in attempts})!=len(attempts):
        raise ValueError("Missing or repeated trial identifier")
    rows=[measure(r,w) for r,w in zip(tables["runs"],attempts,strict=True)]
    with Path(destination).open("x",encoding="utf8",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return rows
