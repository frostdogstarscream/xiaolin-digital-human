"""Join receiver counters strictly inside a pair of presented frames.

No cross-device clock arithmetic. A freeze counter and a callback interval
are different observations. An interval of 140 ms is an analysis trigger,
not an attempt to recreate Chromium's freeze algorithm.
"""
from bisect import bisect_right, bisect_left
from collections import Counter
import csv
import math
from statistics import median

KEYS = ("version", "period", "busy", "errors", "hidden", "missing",
        "changed", "overflow", "pending")
FIELDS = ("seq", "epoch", "begin_ms", "end_ms", "video_ms", "audio_ms", "video_age_ms",
          "audio_age_ms", "video_packets", "audio_packets", "received", "decoded",
          "dropped", "keys", "video_loss", "audio_loss", "freezes", "freeze_ms",
          "video_total", "video_discarded", "playing")
ESSENTIAL = ("video_ms", "audio_ms", "video_packets", "audio_packets",
             "received", "decoded", "dropped")
DIFF = FIELDS[8:-1]
LOSS = ("video_loss", "audio_loss")


def natural(value, minimum=0):
    return type(value) is int and minimum <= value < 2**53


def decode(data):
    if (not isinstance(data,dict) or set(data)!=set(KEYS) | {"rows"}
            or any(not natural(data[k]) for k in KEYS)
            or data["version"]!=1 or data["period"]!=60 or data["pending"]>1
            or not isinstance(data["rows"],list) or len(data["rows"])>3072 or
            data["overflow"]!=int(len(data["rows"])==3072)):
        raise ValueError("Unexpected receiver timeline")
    prior = None
    rows = []
    for item in data["rows"]:
        if not isinstance(item,list) or len(item)!=len(FIELDS):
            raise ValueError("Malformed receiver entry")
        row=dict(zip(FIELDS,item))
        for i,(k,v) in enumerate(row.items()):
            if 4<=i<20 and v is None:
                continue
            if not natural(v,-2147483648 if k in LOSS else 0):
                raise ValueError("Invalid receiver field "+k)
        if (row["playing"]>1 or not row["seq"] or not row["epoch"]
                or row["end_ms"]<row["begin_ms"] or any(
                    row[k] is not None and not row["end_ms"]-1000 <= row[k] <= row["end_ms"]+2
                    for k in ("audio_ms","video_ms"))
                or any(row[k] is not None and row[k]>60000 for k in ("video_age_ms","audio_age_ms"))):
            raise ValueError("Invalid receiver timing")
        if prior and (row["seq"]<=prior["seq"] or row["epoch"]<prior["epoch"]
                      or row["begin_ms"]<prior["end_ms"]):
            raise ValueError("Unordered receiver samples")
        rows.append(row)
        prior=row
    return rows


def status(data, rows):
    if data is None:
        return dict(scope="absent",samples=0)
    playable=[s for s in rows if s["playing"]]
    timed=[s for s in playable if all(s[k] is not None for k in ESSENTIAL)]
    read_ms=sorted(s["end_ms"]-s["begin_ms"] for s in rows)
    periods=[b["video_ms"]-a["video_ms"] for a,b in zip(timed,timed[1:])
             if b["epoch"]==a["epoch"] and b["seq"]==a["seq"]+1]
    good=sum(0<x<=150 for x in periods)
    scope="measured"
    if any(data[k] for k in ("errors","hidden","overflow","changed")):
        scope="incomplete"
    elif len(timed)<100 or len(timed)<.95*len(playable) or good<.9*(len(timed)-1):
        scope="coverage"
    elif len({s["epoch"] for s in playable})!=1:
        scope="changed"
    return dict(scope=scope, samples=len(rows),playing=len(playable),timed=len(timed),
                regular=good, **{k:data[k] for k in KEYS},
                read_p95=read_ms[math.ceil(.95*len(rows))-1] if rows else None,
                period_median=median(periods) if periods else None)


def inside(rows, left, right):
    # Include both the request span and the actual report clocks, including
    # cached reports. A two millisecond guard covers independent rounding.
    return [s for s in rows if s["playing"] and s["begin_ms"]>=left+2
            and s["end_ms"]<=right-2 and all(s[k] is not None for k in ESSENTIAL)
            and min(s["video_ms"],s["audio_ms"])>=left+2
            and max(s["video_ms"],s["audio_ms"])<=right-2]


def classify(rows, left, right):
    part=inside(rows,left,right)
    note=dict(samples=len(part))
    if len(part)<2:
        return dict(note,outcome="insufficient")
    values=Counter()
    for a,b in zip(part,part[1:]):
        if a["epoch"]!=b["epoch"] or b["seq"]!=a["seq"]+1:
            return dict(note,outcome="discontinuous")
        for k in ("video_ms","audio_ms"):
            if not 0<b[k]-a[k]<=150:
                return dict(note,outcome="timing")
        for k in DIFF:
            if a[k] is None or b[k] is None:
                values[k]=None
            elif b[k]<a[k] and k not in LOSS:
                return dict(note,outcome="counter_reset")
            elif values.get(k,0) is not None:
                values[k]+=b[k]-a[k]
    note.update(values)
    note["covered_ms"]=part[-1]["video_ms"]-part[0]["video_ms"]
    note["first_ms"]=part[0]["video_ms"]-left
    note["last_ms"]=right-part[-1]["video_ms"]
    note["packet_age_ms"]=part[-1]["video_age_ms"]
    if values["decoded"]:
        outcome="decoding"
    elif values["received"]:
        outcome="assembled"
    elif values["video_packets"]:
        outcome="packets"
    elif values["audio_packets"]:
        outcome="audio_only"
    else:
        outcome="no_counter_progress"
    return dict(note,outcome=outcome)


def gaps(frames, samples):
    ends=[s["end_ms"] for s in samples]
    results=[]
    prev=None
    for f in frames:
        number,t=f["frame"],f["presentation_ms"]
        if not natural(number,1) or not natural(t):
            raise ValueError("Invalid presented frame")
        if prev:
            left=prev["presentation_ms"]
            steps=number-prev["frame"]
            if steps<1 or t<left or f.get("run")!=prev.get("run"):
                raise ValueError("Cannot mix frame epochs or calls")
            if t-left>=140:
                region=samples[bisect_left(ends,left):bisect_right(ends,t)]
                detail=(classify(region,left,t) if steps==1 else dict(outcome="missed_callback"))
                results.append(dict(frame=number,begin=left,end=t,gap_ms=t-left,steps=steps,**detail))
        prev=f
    return results


def inspect(data,frames):
    samples=decode(data) if data is not None else []
    summary=status(data,samples)
    pairs=gaps(frames,samples)
    summary["gaps"]=len(pairs)
    summary["single_step"]=sum(g["steps"]==1 for g in pairs)
    summary["covered"]=sum("covered_ms" in g for g in pairs)
    return summary,samples,pairs


def export(folder, observations):
    summaries,points,events=[],[],[]
    for index,(data,frames) in enumerate(observations,1):
        summary,samples,pairs=inspect(data,frames)
        summaries.append(dict(index=index,**summary))
        points.extend(dict(index=index,**s) for s in samples)
        events.extend(dict(index=index,**pair) for pair in pairs)
    if not summaries:
        raise ValueError("No registered observations")
    for name,entries in (("quality",summaries),("reports",points),("gaps",events)):
        fields=list(dict.fromkeys(k for row in entries for k in row)) or ["index"]
        with (folder/("ingress-"+name+".csv")).open("x",encoding="utf-8",newline="") as f:
            w=csv.DictWriter(f,fieldnames=fields,lineterminator="\n")
            w.writeheader()
            w.writerows(entries)
    return summaries,points,events
