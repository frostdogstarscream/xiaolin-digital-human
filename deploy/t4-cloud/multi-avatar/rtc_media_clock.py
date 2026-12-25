"""Measure paired media-unit progress, separately from the browser's playout estimate."""
import bisect
import hashlib
import json
import math
from pathlib import Path
from statistics import median

from rtc_voice_experiment import audit

MASK=(1<<24)-1
LIMIT=6000
KINDS={"audio":960, "video":1800}


def finite(value):
    return type(value) in (int,float) and -1e12<value<1e12


def whole(value,limit):
    return type(value) is int and 0<=value<=limit


def p95(values):
    if not values:
        return None
    return sorted(values)[math.ceil(.95*len(values))-1]


def origins(windows):
    """Verify both origins and the 20 ms encoder cadence before using a sample."""
    fixed={}
    counts=dict.fromkeys(KINDS,0)
    if not windows:
        raise ValueError("absent")
    for w in windows:
        if (w.get("clock_bound")!=1 or w.get("clock_faults")!=0
                or type(w["clock_bound"]) is not int or type(w["clock_faults"]) is not int):
            raise ValueError("encoder")
        for kind in KINDS:
            phase="clock_"+kind+"_phase"
            count=w.get("clock_"+kind+"_units")
            if not whole(count,LIMIT) or count<counts[kind]:
                raise ValueError("cadence")
            counts[kind]=count
            if phase in w:
                if (not count or not whole(w[phase],MASK) or
                        fixed.setdefault(kind,w[phase])!=w[phase]):
                    raise ValueError("phase")
    if fixed.keys()!=KINDS.keys():
        raise ValueError("missing_phase")
    return fixed


def position(stamp,kind,phase):
    if not whole(stamp,MASK):
        raise ValueError("stamp")
    delta=(stamp-phase[kind])&MASK
    n,rest=divmod(delta,KINDS[kind])
    if rest or n>=LIMIT:
        raise ValueError("grid")
    return n


def clean_audio(rows,phase):
    pts=[]
    for r in rows:
        if not isinstance(r,list) or len(r)!=4:
            raise ValueError("audio_shape")
        stamp,time,now,level=r
        if (not all(finite(x) and x>=0 for x in (time,now))
                or not -5<=now-time<1000 or level is not None and not whole(level,1)):
            raise ValueError("audio_time")
        n=position(stamp,"audio",phase)
        if pts and (n<=pts[-1][1] or now<pts[-1][3] or time<=pts[-1][0]):
            raise ValueError("audio_order")
        pts.append((time,n,level,now))
    return pts


def join(clock,windows,frames):
    """Match frame numbers and use *only* a short, two-sided audio bracket."""
    phase=origins(windows)
    if not isinstance(clock,dict) or any(not whole(clock.get(k),0) for k in
                                        ("errors","invalid","changed","overflow")):
        raise ValueError("receiver")
    if not all(isinstance(clock.get(k),list) and 1<=len(clock[k])<=LIMIT for k in KINDS):
        raise ValueError("empty")
    audio=clean_audio(clock["audio"],phase)
    # The final report can trail the receiver by up to two reporting windows.
    # Never let a late discontinuity silently create a new 20 ms time base.
    last=windows[-1]
    if audio[-1][1]>=last["clock_audio_units"]+100:
        raise ValueError("audio_range")
    times=[a[0] for a in audio]
    known={(x["frame"],x["presentation_ms"]):x["display_ms"] for x in frames}
    if len(known)!=len(frames) or not known:
        raise ValueError("ambiguous_frame")
    out=[]
    for r in clock["video"]:
        if not isinstance(r,list) or len(r)!=5:
            raise ValueError("video_shape")
        frame,present,t,stamp,source=r
        if (not whole(frame,1_000_000) or not whole(present,10_000_000)
                or not finite(t) or t<0 or source is not None and (not finite(source) or source<0)):
            raise ValueError("video_time")
        n=position(stamp,"video",phase)
        if n>=last["clock_video_units"]+100:
            raise ValueError("video_range")
        if out and (frame<=out[-1]["frame"] or n<=out[-1]["video_unit"]):
            raise ValueError("video_order")
        row=dict(frame=frame,presentation_ms=present,display_target_ms=t,video_unit=n,
                 source_delta_ms=None,reason="",audio_before=None,audio_after=None,
                 audio_span_ms=None,previous_level_high=None,clock_difference_ms=None)
        out.append(row)
        actual=known.get((frame,present))
        if not finite(actual) or abs(actual-t)>1:
            row["reason"]="unmatched"
            continue
        if source is None:
            row["reason"]="no_video_source"
            continue
        row["source_delta_ms"]=round(t-source,1)
        if not -20<=t-source<=120:
            row["reason"]="uncertain_display"
            continue
        j=bisect.bisect_right(times,t)
        if not 0<j<len(audio):
            row["reason"]="no_bracket"
            continue
        start,left,level,_=audio[j-1]
        end,right,_,_=audio[j]
        span=end-start
        row.update(audio_before=left,audio_after=right,audio_span_ms=round(span,1),
                   previous_level_high=level)
        if span>80 or right-left>4:
            row["reason"]="wide_bracket"
            continue
        expected=left+(t-start)*(right-left)/span
        row["clock_difference_ms"]=round((expected-n)*20,2)
    if (not whole(clock.get("missing"),len(out)) or
            sum(r[4] is None for r in clock["video"])!=clock["missing"]):
        raise ValueError("missing_count")
    return out


def metrics(rows,total):
    pairs=[r for r in rows if not r["reason"]]
    values=[r["clock_difference_ms"] for r in pairs]
    source=[r["source_delta_ms"] for r in rows if r["source_delta_ms"] is not None]
    voiced=[abs(r["clock_difference_ms"]) for r in pairs if r["previous_level_high"]==1]
    if len(rows)>total or not total:
        raise ValueError("extra_frames")
    return dict(clock_result="observed" if len(values)>=100 and len(values)/total>=.9 else "sparse",
                clock_total=total,clock_measured=len(rows),clock_joined=len(values),
                clock_coverage=round(len(values)/total,5),clock_voiced=len(voiced),
                clock_signed_ms=round(median(values),2) if values else None,
                clock_abs_p95_ms=p95(list(map(abs,values))),clock_level_p95_ms=p95(voiced),
                clock_source_p95_ms=p95(source),
                clock_no_bracket=sum(r["reason"] in ("no_bracket","wide_bracket") for r in rows))


def audit_clocks(source: Path,plans):
    tables=audit(source,plans,"WLAN")
    attempts=[json.loads(line) for line in (source/"ab.jsonl").read_bytes().splitlines()]
    meter=hashlib.sha256((source/"sealed/rtc_media_clock.cjs").read_bytes()).hexdigest()
    harness=hashlib.sha256((source/"port.cjs").read_bytes()).hexdigest()
    tables["clocks"]=[]
    for plan,run,w,check in zip(plans,tables["runs"],attempts,tables["checks"],strict=True):
        if run["run"]!=check["run"]:
            raise ValueError("Clock check order does not match attempts")
        enabled=plan["config"]=="b4clock"
        if (plan["config"] not in ("b4clock","b4slice") or plan["arm"]!=("B" if enabled else "A")
                or plan.get("clock_probe")!=meter or plan.get("harness")!=harness
                or w.get("clock_probe")!=meter or w.get("harness")!=harness
                or plan.get("media_clock")!=str(int(enabled))):
            raise ValueError("Unknown clock experiment")
        path=source/(run["run"]+".clock.json")
        windows=w.get("stats",{}).get("media",[])
        if not enabled:
            if path.exists() or any(k.startswith("clock_") for m in windows for k in m):
                raise ValueError("Unexpected clock trace on the baseline")
            run.update(clock_result="off")
            continue
        if not path.is_file():
            run.update(clock_result="absent")
        else:
            pages=path.read_bytes()
            if len(pages)>2_000_000 or hashlib.sha256(pages).hexdigest()!=w.get("clock_file"):
                raise ValueError("Clock file changed")
            frames=[r for r in tables["frames"] if r["run"]==run["run"]]
            try:
                rows=join(json.loads(pages),windows,frames)
                run.update(metrics(rows,len(frames)))
            except ValueError as issue:
                # Export a controlled code only, never an arbitrary parser diagnostic.
                run.update(clock_result="invalid",clock_issue=str(issue) if str(issue).isidentifier() else "format")
            else:
                tables["clocks"].extend(dict(run=run["run"],**r) for r in rows)
        if run["status"]=="ok" and run["clock_result"]!="observed":
            run["status"]="clock_review"
            if not check.get("reason"):
                check["reason"]="clock_"+run["clock_result"]
    return tables
