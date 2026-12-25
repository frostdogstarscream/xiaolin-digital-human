"""Build a read-only local index and optionally regenerate individual frame reports."""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import re

from compare_rtc_trials import summarize
from rtc_latency import read, MODEL
from rtc_trial_report import export as trace
from rtc_playout_history import counters, balanced


LABELS = {
    "41":"弱网整形校准", "42":"单项筛选", "43":"原版与分批发包",
    "43-special":"打断与重连", "44":"小帧发包", "44-pause":"停顿探查",
    "45":"续说保护", "46":"起步码率", "47":"提前语义判断", "48":"成对缓冲",
    "49":"连续待机", "410":"重传高峰", "411":"续说判断时限", "412":"中继接收队列",
    "414":"接收机采样", "416":"线路自动恢复", "417":"Main 编码", "418":"编码速率反馈",
    "421":"首问题序", "422":"直连探测超时", "423":"音画时钟校验", "424":"统计超时恢复", "425":"内存归因", "426":"直连与无线通知",
    "428":"Opus 内存复核", "429":"Opus 会话对照", "430":"两小时唤醒复核", "431":"浏览器播放计数",
    "432":"待机释放确认"
}
NUMBERS = """questions decode_fps submit_fps callback_fps freeze_ms freezes video_lost audio_lost
             window_vloss window_aloss window_freeze_ms max_gap_ms seconds av_p95 mbps width height
             route_ok dropped""".split()
TIMES = "turn firstMs asrMs modelMs renderMs browserMs stop_to_created_ms created_to_pcm_ms".split()
STRICT = "freezes freeze_ms video_lost audio_lost dropped seconds n".split()
MEDIANS = "decode_fps submit_fps callback_fps av_p95".split()


def token(value, *, optional=False):
    if optional and value in ("",None):
        return ""
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,56}",value):
        raise ValueError("Invalid summary key")
    return value


def number(n):
    if n in ("",None):
        return None
    if type(n) is bool or not math.isfinite(float(n)) or float(n)<0:
        raise ValueError("Invalid measurement")
    value = float(n)
    return int(value) if value.is_integer() else value


def group_view(summary):
    out = {}
    for arm in ("A","B"):
        a = summary["results"][arm]
        item = {k:number(a[k]) for k in STRICT}
        item.update({k:number(a[k]["median"]) for k in MEDIANS})
        item.update(onset=number(a["firstMs"]["median"]),p95=number(a["firstMs"]["p95"]),
                    build=token(a["build"]))
        out[arm] = item
    return out


def comparisons(root,runs,turns):
    """Rebuild each predeclared strict result. Never infer eligibility from an OK row."""
    out = []
    used = set()
    for path in sorted(root.glob("strict*.json")):
        for mode,record in json.loads(path.read_bytes()).items():
            if "blocks" in record:
                blocks = record["blocks"]
            elif root.name=="rtc-b43":
                blocks = list(dict.fromkeys(r["block"] for r in runs if r["mode"]==mode))
            else:
                raise ValueError("Missing strict block list")
            if not blocks or used.intersection(blocks):
                raise ValueError("Missing or reused block")
            checked = summarize(runs,turns,"A","B",blocks,model="flash",mode=mode,strict=True,
                                switch=record.get("switch"))
            if checked != record.get("summary",record):
                raise ValueError("Recorded strict result no longer matches trial rows")
            used.update(blocks)
            result = group_view(checked)
            for arm in ('A','B'):
                result[arm]['conceal_ms'] = balanced(runs,blocks,arm)
            out.append(dict(mode=token(mode), blocks=[token(b) for b in blocks],
                            experiment=token(record.get("switch"),optional=True),
                            results=result))
    return out


def collect(root,key,seen):
    rows,turns = read(root,"runs"), read(root,"turns")
    if not rows or len({r["slot"] for r in rows})!=len(rows):
        raise ValueError("Missing or repeated slots")
    reasons = {}
    stops = {}
    if (root/"avatar-engine-rtc-checks.csv").is_file():
        for c in read(root,"checks"):
            if c["run"] in reasons:
                raise ValueError("Repeated check")
            reasons[c["run"]] = token(c["reason"],optional=True)
            if (c["reason"] == "guard_stop" and c.get("complete_summary")=="0"
                    and c.get("summary_count")==""):
                stops[c["run"]] = (c.get("slot"), c.get("scenario"))
    playout = counters(root,rows)
    timings = defaultdict(list)
    for item in turns:
        timings[item["run"]].append({k:number(item.get(k)) for k in TIMES})
    cards = []
    for r in rows:
        run = r["run"]
        # Retain guard interruptions in the attempted denominator. Only
        # independent checks for the same uncompleted slot can attest a stop.
        stopped = (r["status"]=="guard_stop" and r["parallel"]=="1"
                   and r["questions"]=="" and not timings.get(run)
                   and stops.get(run)==(r["slot"],r["mode"]))
        if (not token(run) or run in seen or r["model"] not in ("",MODEL) or
                r["entry"]!="6445" or (r["parallel"]!="0" and not stopped) or (not r["model"] and r["status"]=="ok")):
            raise ValueError("Duplicate run or unexpected scope")
        seen.add(run)
        item = {k:token(r[k]) for k in ("slot","mode","block","arm","config","status")}
        item.update({k:token(r.get(k),optional=True)
                     for k in ("build","wake_status","ice","protocol","relay")})
        item.update({k:number(r.get(k)) for k in NUMBERS})
        item.update(playout[run])
        replies = timings.pop(run,[])
        if (item["questions"] not in (None,len(replies)) or
                (item["status"]=="ok" and item["questions"] is None) or
                [v["turn"] for v in replies]!=list(range(1,len(replies)+1))
                or any(v["firstMs"] is None for v in replies)):
            raise ValueError("Turn count or index mismatch")
        if (root/"avatar-engine-rtc-checks.csv").is_file() and run not in reasons:
            raise ValueError("Missing independent check")
        item.update(stage=key, model_seen=r["model"]==MODEL,
                    reason=reasons.pop(run,""), answers=replies)
        cards.append(item)
    if timings or reasons:
        raise ValueError("Unassigned measurements")
    return dict(key=key,label=LABELS[key],runs=cards, strict=comparisons(root,rows,turns))


def build(docs, dest, *, with_frames=False, stages=None):
    selected = list(stages) if stages is not None else [
        k for k in LABELS if (docs/("rtc-b"+k)/"avatar-engine-rtc-runs.csv").is_file()]
    if not selected or len(selected)!=len(set(selected)) or not set(selected)<=set(LABELS):
        raise ValueError("Expected recorded batches")
    seen = set()
    reports = [collect(docs/("rtc-b"+k),k,seen) for k in selected]
    raw = json.dumps(dict(stages=reports,frames=with_frames),ensure_ascii=True,
                     separators=(",",":"),allow_nan=False).replace("<",r"\u003c")
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    dest.mkdir(parents=True, exist_ok=False)
    if with_frames:
        for k in selected:
            trace(docs/("rtc-b"+k),dest/("B"+k+".html"))
    (dest/"index.html").write_text(template.replace("/*DATA*/null",raw),encoding="utf8")
    return dict(stages=len(reports),attempts=len(seen),
                questions=sum(len(row["answers"]) for batch in reports for row in batch["runs"]),
                contrasts=sum(len(i["strict"]) for i in reports))


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("docs",type=Path)
    parser.add_argument("target",type=Path)
    parser.add_argument("--frames",action="store_true")
    args = parser.parse_args()
    print(build(args.docs,args.target,with_frames=args.frames))
