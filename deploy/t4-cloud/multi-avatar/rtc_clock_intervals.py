"""Reconcile long video intervals with source updates sampled on the same browser clock."""
import argparse
import bisect
import csv
from hashlib import sha256
import json
from pathlib import Path
import re

import rtc_media_clock as paired

PLAN = "c6ca1c80a8506bc93ee283f7fdb1ee00d5f60d778625699b05ba7386bd3d040b"


def interior(samples, start, end):
    times = [start] + [q[0] for q in samples] + [end]
    gaps = [b - a for a, b in zip(times, times[1:])]
    if min(gaps) <= 0 or any(b[1] <= a[1] for a, b in zip(samples, samples[1:])):
        raise ValueError("nonmonotonic")
    max_step = max((b[1] - a[1] for a, b in zip(samples, samples[1:])), default=None)
    lag = max((a[3] - a[0] for a in samples), default=None)
    state = ("few" if len(samples) < 3 else "time_gap" if max(gaps) > 80
             else "unit_jump" if max_step > 4 else "late_read" if lag > 80 else "progress")
    return dict(audio_state=state, updates=len(samples),
                audio_span_ms=(samples[-1][1] - samples[0][1]) * 20 if len(samples) >= 2 else None,
                max_time_gap_ms=round(max(gaps), 3), max_unit_step=max_step,
                high=sum(a[2] == 1 for a in samples), missing_level=sum(a[2] is None for a in samples),
                max_read_lag_ms=round(lag, 3) if lag is not None else None)


def intervals(video, audio):
    times = [x[0] for x in audio]
    if any(a >= b for a, b in zip(times, times[1:])):
        raise ValueError("audio order")
    points = []
    for index, (x, y) in enumerate(zip(video, video[1:]), 1):
        start, end = x["display_target_ms"], y["display_target_ms"]
        submitted = y["frame"] - x["frame"]
        source = y["video_unit"] - x["video_unit"]
        if submitted <= 0 or source <= 0 or not paired.finite(end - start) or end < start:
            raise ValueError("video order")
        if end - start < 120:
            continue
        # Neither adjacent boundary is an interior observation.
        part = audio[bisect.bisect_right(times, start):bisect.bisect_left(times, end)]
        seen = interior(part, start, end)
        delta = None
        if any(row["reason"] not in ("", "no_bracket", "wide_bracket") for row in (x, y)):
            quality = "uncertain_video"
        elif x["reason"] or y["reason"]:
            quality = "unbracketed"
        else:
            quality = "paired"
            delta = round(y["clock_difference_ms"] - x["clock_difference_ms"], 2)
        points.append(dict(index=index, gap_ms=round(end - start, 3), submissions=submitted,
                           video_advance_ms=20 * source, endpoints=quality, delta_ms=delta, **seen))
    return points


def read_locked(source, path, partial=False):
    body = path.read_bytes()
    if sha256(body).hexdigest() != PLAN or (source / "plan.csv").read_bytes() != body:
        raise ValueError("unregistered clock plan")
    plans = list(csv.DictReader(body.decode("utf-8-sig").splitlines()))
    records = [json.loads(line) for line in (source / "ab.jsonl").read_bytes().splitlines()]
    if not 0 < len(records) <= len(plans) or not partial and len(records) != len(plans):
        raise ValueError("incomplete clock series")
    ids = [w.get("key") for w in records]
    if (any(not isinstance(x, str) or not re.fullmatch("[0-9a-f]{12}", x) for x in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("clock identities")
    return plans[:len(records)], records


def process(source, path, *, partial=False):
    plans, records = read_locked(source, path, partial)
    tables = paired.audit_clocks(source, plans)
    summary, detail = [], []
    for p, w, row in zip(plans, records, tables["runs"], strict=True):
        if p["arm"] != "B":
            continue
        info = dict(slot=p["slot"], probe=int(int(p["slot"][1:]) < 2), mode=p["mode"])
        status = row["clock_result"]
        if row["status"] != "ok" or status != "observed":
            summary.append(dict(**info, status="other_review" if status == "observed" else status))
            continue
        if row["run"] != w["key"] + "-" + p["mode"]:
            raise ValueError("clock run")
        raw = (source / (row["run"] + ".clock.json")).read_bytes()
        if sha256(raw).hexdigest() != w.get("clock_file"):
            raise ValueError("clock digest")
        phase = paired.origins(w["stats"]["media"])
        audio = paired.clean_audio(json.loads(raw)["audio"], phase)
        video = [r for r in tables["clocks"] if r["run"] == row["run"]]
        if len(video) != row["clock_measured"] or not video:
            raise ValueError("clock frames")
        try:
            points = intervals(video, audio)
        except ValueError:
            summary.append(dict(**info, status="invalid_interval"))
            continue
        detail.extend(dict(**info, **item) for item in points)
        for kind, consecutive in (("adjacent", True), ("skipped", False)):
            items = [r for r in points if (r["submissions"] == 1) == consecutive]
            valid = [r for r in items if r["endpoints"] != "uncertain_video"]
            progress = [r for r in valid if r["audio_state"] == "progress"]
            summary.append(dict(**info, status="measured", kind=kind, count=len(items),
                                total_ms=round(sum(r["gap_ms"] for r in items), 3),
                                valid=len(valid), paired=sum(r["endpoints"] == "paired" for r in items),
                                progress=len(progress), with_level=sum(r["high"] > 0 for r in progress)))
    return summary, detail


def save(path, data):
    with path.open("x", encoding="utf-8", newline="") as f:
        names = list(dict.fromkeys(k for r in data for k in r)) or ["slot"]
        dest = csv.DictWriter(f, fieldnames=names, lineterminator="\n")
        dest.writeheader()
        dest.writerows(data)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "plan", "dest"):
        cli.add_argument(key, type=Path)
    cli.add_argument("--partial", action="store_true")
    args = cli.parse_args()
    overview, trace = process(args.source, args.plan, partial=args.partial)
    args.dest.mkdir(parents=True, exist_ok=False)
    save(args.dest / "summary.csv", overview)
    save(args.dest / "intervals.csv", trace)
