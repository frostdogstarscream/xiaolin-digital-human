"""Offline-only signal quality at and after a bitrate step, with no role data."""
import argparse
import json
from pathlib import Path
from statistics import median

from rtc_efficiency_summary import write
from rtc_encode_summary import AREAS, checked_pairs, describe, lag, number
from rtc_transition_probe import PATHS, schedule


def phases(name):
    start, end = PATHS[name]
    return {phase:(a,b) for phase,a,b in (("before",0,start),("low",start,end),
                                           ("after",end,156)) if b>a}


def quality(rows):
    left,right=rows[::2],rows[1::2]
    if not left or len(left)!=len(right):
        raise ValueError("Incomplete interval")
    result={"n":len(left)}
    failures=[]
    for region in AREAS:
        for metric in ("psnr","ssim8"):
            field=region+"_"+metric
            delta=describe([b[field]-a[field] for a,b in zip(left,right)
                            if a[field] is not None and b[field] is not None])
            result[field]=delta
            if (delta["n"]!=len(left) or
                    (metric=="psnr" and (delta["median"]<-.25 or delta["p05"]<-1.5)) or
                    (metric=="ssim8" and delta["median"]<-.00025)):
                failures.append(field)
    result["uv_delta"]=median(b["uv_mae"]-a["uv_mae"] for a,b in zip(left,right))
    if result["uv_delta"]>.025:
        failures.append("chroma")
    return dict(result,issues=failures)


def segment(rows):
    result=quality(rows)
    for arm,items in (("A",rows[::2]),("B",rows[1::2])):
        result[arm]=dict(
            kbps=round(sum(r["payload"] for r in items)*8/(len(items)*20),3),
            peak=max(r["payload"] for r in items),
            lag_frames=lag(items), encode_us=describe([r["encode_us"] for r in items]),
            idrs=[r["i"] for r in items if r["idr"]],
            context_mismatches=sum(r["reported"]!=r["target"] for r in items),
            **{k:describe([r[k] for r in items]) for k in ("mouth_psnr","mouth_ssim8","uv_mae")})
    return result


def recovery(rows,start,window=10):
    # Completion of the first 10-frame window, and of the first window
    # after which no subsequent overlapping window fails. Null is censored.
    passed=[not quality(rows[2*i:2*(i+window)])["issues"]
            for i in range(start,len(rows)//2-window+1)]
    first=next((i for i,v in enumerate(passed) if v),None)
    stable=next((i for i,v in enumerate(passed) if v and all(passed[i:])),None)
    return dict(window=window, windows=len(passed), good=sum(passed),
                first_end_ms=None if first is None else (first+window)*20,
                stable_end_ms=None if stable is None else (stable+window)*20,
                observed_ms=20*(len(rows)//2-start))


def assess(data,name,reverse=False):
    if (name not in PATHS or type(reverse) is not bool or data.get("profile")!=name
            or data.get("reverse") is not reverse):
        raise ValueError("Replay assignment mismatch")
    rows=checked_pairs(data,expected=156,target_for_frame=lambda i:schedule(name,i))
    for clean,row in zip(rows,data["pairs"],strict=True):
        count=number(row,"nals",1,100_000,True)
        payload=number(row,"payload",count,clean["bytes"],True)
        if payload+4*count!=clean["bytes"]:
            raise ValueError("NAL framing mismatch")
        clean.update(encode_us=number(row,"encode_us",1,10_000_000,True),
                     nals=count, payload=payload, filler=number(row,"filler",0,clean["bytes"],True),
                     sequence_headers=number(row,"sequence_headers",int(clean["i"]==0),count,True),
                     uv_mae=number(row,"uv_mae",0,255))
    by_phase={k:segment(rows[2*a:2*b]) for k,(a,b) in phases(name).items()}
    result=dict(profile=name,reverse=reverse,segments=by_phase,all=segment(rows))
    if "after" in by_phase:
        result["recovery"]=recovery(rows,PATHS[name][1])
    return rows,result


def export(source,dest,name,reverse=False):
    rows,report=assess(json.loads(source.read_bytes()),name,reverse)
    return write(rows,report,dest)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("source",type=Path)
    p.add_argument("dest",type=Path)
    p.add_argument("profile",choices=tuple(PATHS))
    p.add_argument("--reverse",action="store_true")
    a=p.parse_args()
    report=export(a.source,a.dest,a.profile,a.reverse)
    print({k:v["issues"] for k,v in report["segments"].items()})
