"""Reconcile the first server reporting window against subsequent route feedback."""
import argparse
from collections import defaultdict
import csv
import gzip
from hashlib import sha256
import json
from pathlib import Path

PLANS = {
    412: "4e0cba9cbc3817eec1408c7bafe8da2802978cfde799f158b586c2034dda2aa4",
    417: "711abf6c5b886ddb49b3f044766b271de4664c963c4347d96245daf7cb0cbe60",
    423: "c6ca1c80a8506bc93ee283f7fdb1ee00d5f60d778625699b05ba7386bd3d040b",
    488: "a736f5b33182e492e5e0a34c2726ae70435e39ba76ed80a4489637cb46d14fa6",
}
ROUTES = {"ordinary": ("prflx", "", 1), "relay": ("relay", "udp", 2),
          **{k: ("relay", "tcp", 3) for k in ("relay_tcp", "calibrated", "calibrated_rate")}}
REQUIRED = ("nack_requests", "history_misses", "nack_coalesced", "video_lost",
            "freeze_ms", "sent_frames", "tcp_sliced_frames")
EXTRA = ("audio_lost", "initial_video_frames", "initial_video_bytes")


def count(value):
    if type(value) is not int or value < 0:
        raise ValueError("Expected nonnegative integer counter")
    return value


def locate(windows, key):
    for r in windows:
        if key not in r:
            return None
        if r[key]:
            return r["window"]
    return 0


def examine(p, run, windows):
    if not windows or any(run[k] != p[k] for k in ("slot", "mode", "arm", "build", "config", "model", "block")):
        raise ValueError("Replay plan mismatch")
    mode = p["mode"]
    ice, relay, route = ROUTES[mode]
    if (run["model"] != "qwen-audio-3.1-realtime-flash"
            or (run["ice"], run["relay"]) != (ice, relay)
            or run["route_before"] != "12" or run["route_after"] != "12"
            or run["route_ok"] not in ("0","1") or run["peer_stable"] not in ("0","1")):
        raise ValueError("Conflicting route metadata")
    for i, w in enumerate(windows, 1):
        if (count(w["window"]) != i or count(w["route_id"]) != route or w["run"] != run["run"]):
            raise ValueError("Missing or mixed route window")
        for k in REQUIRED + EXTRA:
            if k in REQUIRED or k in w:
                count(w[k])
        if (w["history_misses"] + w["nack_coalesced"] > w["nack_requests"]
                or w["tcp_sliced_frames"] > w["sent_frames"]
                or route != 3 and w["tcp_sliced_frames"]):
            raise ValueError("Invalid request or pacing counts")
    first = windows[0]
    if first["tcp_sliced_frames"]:
        raise ValueError("First-window slicing predates the replay protocol")
    out = {k:p[k] for k in ("slot", "mode", "arm", "config")}
    out.update(passed=int(run["status"] == "ok"),
               route_verified=int(run["route_ok"] == run["peer_stable"] == "1"),
               windows=len(windows), run_freeze_ms=count(int(run["freeze_ms"])) if run["freeze_ms"] else None)
    for key in REQUIRED + EXTRA:
        out["initial_" + key if not key.startswith("initial_") else key] = first.get(key)
        if key.startswith("initial_"):
            continue
        out["subsequent_" + key] = (sum(w[key] for w in windows[1:])
                                    if all(key in w for w in windows[1:]) else None)
    for key in ("nack_requests", "video_lost", "audio_lost", "freeze_ms", "tcp_sliced_frames"):
        out["first_window_" + key] = locate(windows, key)
    return out


def process(docs):
    results = []
    seen = set()
    for cohort, digest in PLANS.items():
        root = docs / f"rtc-b{cohort}"
        content = (docs / f"avatar-engine-rtc-b{cohort}-locked.csv").read_bytes()
        if sha256(content).hexdigest() != digest:
            raise ValueError("Unexpected schedule")
        plans = list(csv.DictReader(content.decode("utf-8-sig").splitlines()))
        with (root / "avatar-engine-rtc-runs.csv").open(encoding="utf-8-sig", newline="") as f:
            runs = list(csv.DictReader(f))
        trace = defaultdict(list)
        with gzip.open(root / "media.jsonl.gz", "rt", encoding="utf8") as records:
            for raw in records:
                item = json.loads(raw)
                trace[item["run"]].append(item)
        if len(trace) != len(runs) or set(trace) != {r["run"] for r in runs} or seen.intersection(trace):
            raise ValueError("Missing or duplicate trace")
        seen.update(trace)
        for p, r in zip(plans, runs, strict=True):
            results.append(dict(batch=cohort, **examine(p, r, trace[r["run"]])))
    return results


def export(docs, path):
    rows = process(docs)
    with path.open("x", encoding="utf8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("docs", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    export(args.docs, args.output)
