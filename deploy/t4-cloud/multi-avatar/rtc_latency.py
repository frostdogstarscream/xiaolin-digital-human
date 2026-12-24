"""Audit browser first sound and same-clip repeats in isolated Flash trials.

Times have different origins. In particular, a browser notice is not the
server PCM event. Keep the signed disagreement, never charge it to the model.
"""
import argparse
from collections import defaultdict
import csv
import math
from pathlib import Path
import re
from statistics import median


MODEL = "qwen-audio-3.1-realtime-flash"
FIELDS = {"sound": "firstMs", "stop": "asrMs", "model": "modelMs", "render": "renderMs",
          "after_notice": "browserMs", "create": "stop_to_created_ms",
          "after_create": "created_to_pcm_ms"}
VOICE = {"wire_create": "created_arrival_ms", "wire_pcm": "pcm_arrival_ms",
         "wire_gap": "signal_to_pcm_ms", "queue": "pcm_queue_ms", "loop": "loop_lag_ms",
         "clock": "clock_delta_ms"}
PAIR_MODES = {"ordinary", "idle", "extended"}


def label(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value):
        raise ValueError("Invalid trial label")
    return value


def number(value, *, integer=False, signed=False):
    if isinstance(value, bool) or value in (None, ""):
        raise ValueError("Missing measurement")
    n = float(value)
    if not math.isfinite(n) or not signed and n < 0 or integer and n != int(n):
        raise ValueError("Invalid measurement")
    return int(n) if integer else n


def read(root, name):
    path = root / ("avatar-engine-rtc-" + name + ".csv")
    with path.open(encoding="utf-8-sig", newline="") as reader:
        return list(csv.DictReader(reader))


def index(rows, runs, key):
    out = defaultdict(dict)
    for row in rows:
        run, n = row["run"], number(row[key], integer=True)
        if run not in runs or n < 1 or n in out[run]:
            raise ValueError("Orphan or duplicate measurement")
        out[run][n] = row
    return out


def measure(row, voice):
    times = {k: number(row[v], integer=True, signed=k == "after_notice") for k, v in FIELDS.items()}
    if (not times["sound"] or abs(times["model"] - times["create"] - times["after_create"]) > 1
            or abs(times["model"] - number(row["stop_to_pcm_ms"], integer=True)) > 1):
        raise ValueError("Inconsistent timing")
    times["residual"] = times["sound"] - sum(times[k] for k in ("stop","model","render","after_notice"))
    times["residual_over30"] = int(abs(times["residual"]) > 30)
    times["over3s"] = int(times["sound"] >= 3000)
    if voice is None:
        return dict(times, trace="missing", **dict.fromkeys(VOICE))
    if ((voice["requests"], voice["playback"], voice["browser"]) != ("first_pcm","playing","browser")
            or number(voice["tail_to_reply_ms"]) != times["sound"]
            or number(voice["tail_to_stop_ms"]) != times["stop"]
            or number(voice["play_notice_to_sound_ms"], signed=True) != times["after_notice"]
            or abs(number(voice["pcm_to_play_ms"]) - times["render"]) > 0.501):
        raise ValueError("Browser and server turns disagree")
    for key, column in VOICE.items():
        times[key] = (number(voice[column], signed=True) if voice.get(column) not in ("", None)
                      else None)
    if all(times[k] is not None for k in ("wire_pcm", "wire_create", "wire_gap")):
        if abs(times["wire_pcm"] - times["wire_create"] - times["wire_gap"]) > .003:
            raise ValueError("Disagreement between server arrival timestamps")
    times["trace"] = "ok" if all(times[k] is not None for k in VOICE) else "partial"
    return times


def inspect(batch, rows, turns, voices):
    by_run = {r["run"]: r for r in rows}
    if (not rows or len(rows) != len(by_run) or len(rows) != len({r["slot"] for r in rows})):
        raise ValueError("Missing runs or duplicate slot")
    threads = index(turns, by_run, "turn")
    signals = index(voices, by_run, "server_index")
    attempts, details, pairs = [], [], []
    for run, r in by_run.items():
        group = dict(batch=label(batch), slot=label(r["slot"]), mode=label(r["mode"]),
                     arm=label(r["arm"]), status=label(r["status"]))
        script = threads[run]
        n = number(r["questions"] or 0, integer=True)
        if ((n and r["model"] != MODEL) or len(script) != n
                or sorted(script) != list(range(1,n+1))):
            raise ValueError("Unexpected model, missing or extra browser measurement")
        complete = (r["status"] == "ok" and r["route_ok"] == "1" and r["parallel"] == "0"
                    and r["overflow"] in ("", "0") and n > 0)
        paired = (complete and r["mode"] in PAIR_MODES and n == 6
                  and r["overflow"] == "0" and r["protocol"] == "udp"
                  and r["ice"] in {"host","srflx","prflx"} and r.get("relay") == "")
        linked = 0
        samples = {}
        for i, turn in sorted(script.items()):
            metrics = measure(turn, signals[run].get(i))
            linked += metrics["trace"] != "missing"
            samples[i] = metrics
            details.append(dict(group, complete=int(complete), turn=i, **metrics))
        attempts.append(dict(group, complete=int(complete), questions=n, paired=int(paired),
                             trace_links=linked, server_only=len(signals[run])-linked,
                             missing_traces=n-linked))
        if paired:
            for i in (1, 2, 3):
                a, b = samples[i], samples[i+3]
                diff = {k:a[k]-b[k] for k in (*FIELDS,"residual")}
                pairs.append(dict(group, pair=i, first=a["sound"], repeat=b["sound"],
                                  clean=int(not (a["residual_over30"] or b["residual_over30"])),
                                  **diff))
    return attempts, details, pairs


def distribution(values):
    values = sorted(values)
    n = len(values)
    return (median(values), values[math.ceil(.95*n)-1]) if n else (None, None)


def summarize(details, pairs):
    by_turn, by_pair = defaultdict(list), defaultdict(list)
    for row in details:
        if row["complete"]:
            by_turn[row["batch"],row["mode"],row["arm"],1 if row["turn"] == 1 else 2].append(row)
    for pair in pairs:
        by_pair[pair["batch"],pair["mode"],pair["arm"],pair["pair"]].append(pair)
    groups = []
    for kind, rows in (("position",by_turn), ("paired",by_pair)):
        for (batch,mode,arm,pos), records in sorted(rows.items()):
            data = dict(kind=kind,batch=batch,mode=mode,arm=arm,position=pos,count=len(records))
            if kind == "position":
                data.update(over3s=sum(x["over3s"] for x in records),
                            flagged=sum(x["residual_over30"] for x in records), slower=None)
            else:
                data.update(over3s=None, flagged=sum(not x["clean"] for x in records),
                            slower=sum(x["sound"] > 0 for x in records))
            for k in (*FIELDS,"residual"):
                data[k+"_median"], data[k+"_p95"] = distribution(x[k] for x in records)
            groups.append(data)
    return groups


def export(roots, dest):
    attempts, details, pairs = [], [], []
    batches = set()
    for root in roots:
        name = label(root.name)
        if name in batches:
            raise ValueError("Duplicate batch")
        batches.add(name)
        voices = (read(root,"voice") if (root/"avatar-engine-rtc-voice.csv").exists() else [])
        rows, samples, matches = inspect(name, read(root,"runs"), read(root,"turns"), voices)
        attempts.extend(rows)
        details.extend(samples)
        pairs.extend(matches)
    if not attempts:
        raise ValueError("Missing trials")
    groups = summarize(details,pairs)
    dest.mkdir(parents=True, exist_ok=False)
    for name, rows in (("coverage",attempts), ("segments",details), ("pairs",pairs), ("groups",groups)):
        if rows:
            with (dest/(name+".csv")).open("x", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=tuple(rows[0]), lineterminator="\n")
                w.writeheader()
                w.writerows(rows)
    return attempts, details, pairs, groups


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    parser.add_argument("sources", nargs="+", type=Path)
    args = parser.parse_args()
    print("coverage, segments, pairs, groups:", *map(len,export(args.sources,args.target)))
