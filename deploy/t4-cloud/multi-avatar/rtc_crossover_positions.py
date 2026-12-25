"""Describe measured positions in two separately audited orders. No time pooling."""
from collections import Counter, defaultdict
from math import isfinite
from statistics import median


MODES = ("ordinary", "relay", "relay_tcp", "calibrated")
ORDERS = {"K": "ABBA", "M": "BAAB"}
COUNTS = ("freezes", "freeze_ms", "video_lost", "audio_lost", "head_tail", "aligned")
QUALITY = ("submit_fps", "callback_fps", "av_p95", "detail")


def _good_number(x):
    return type(x) in (int, float) and isfinite(x) and x >= 0


def _values(run, questions, turns):
    if run.get("integration") != "measured":
        return None
    if not (
        run["status"] == "ok" and run["route_ok"] == 1 and run["released"] is True
        and run["model"] == "qwen-audio-3.1-realtime-flash"
        and (run["width"], run["height"], run["target_fps"]) == (1080, 1920, 50)
        and run["head_tail"] == run["questions"] == run["metered"] == questions
        and run["wake_status"] == "on_time" and run["aligned"] == run["speech"] > 0
        and not run["errors"] and not run["gaps"]
    ):
        raise ValueError("inconsistent measured run")
    if [t["turn"] for t in turns] != list(range(1, questions + 1)):
        raise ValueError("turn sequence")
    if any(type(run[k]) is not int or run[k] < 0 for k in COUNTS):
        raise ValueError("media count")
    if not all(_good_number(run[k]) for k in QUALITY):
        raise ValueError("media measure")
    times = [t["firstMs"] for t in turns]
    if not all(_good_number(x) and x > 0 for x in times):
        raise ValueError("first sound")
    return {**{k: run[k] for k in (*COUNTS, *QUALITY)},
            "first_ms": median(times), "peak_ms": max(times)}


def positions(plan, tables, trial):
    """Keep only registered primary blocks, including every failed position.

    Call after the separate immutable package, schedule and attempt audits.
    This function cannot admit a new attempt or promote the underlying result.
    """
    order = ORDERS[trial]
    if len(plan) < 4 or any(p["phase"] != "diagnostic" for p in plan[:4]):
        raise ValueError("preflight")
    by_run = defaultdict(list)
    for t in tables["turns"]:
        by_run[t["run"]].append(t)
    seen, blocks, rows = set(), Counter(), []
    active = None
    for i, (item, run) in enumerate(zip(plan, tables["runs"], strict=True)):
        if run["run"] in seen or item["slot"] != f"{trial}{i:02d}":
            raise ValueError("slot identity")
        seen.add(run["run"])
        if item["phase"] != "primary":
            if len(rows) % 4 or (i >= 4 and item["mode"] in MODES):
                raise ValueError("unexpected omission")
            continue
        if any(item[k] != run[k] for k in ("block", "mode", "arm", "slot", "build")):
            raise ValueError("plan binding")
        mode = item["mode"]
        j = len(rows) % 4
        if mode not in MODES or item["position"] != str(j+1) or item["arm"] != order[j]:
            raise ValueError("order")
        if not j:
            if item["block"] in {r["block"] for r in rows}:
                raise ValueError("duplicate block")
            blocks[mode] += 1
            active = (item["block"], mode)
        if active != (item["block"], mode):
            raise ValueError("block")
        q = 6 if mode == "ordinary" else 3
        if int(item["questions"]) != q:
            raise ValueError("questions")
        values = _values(run, q, by_run[run["run"]])
        row = dict(trial=trial, slot=item["slot"], block=item["block"], mode=mode,
                   cycle=blocks[mode], position=j+1, arm=item["arm"],
                   measured=int(values is not None))
        for name in (*COUNTS, *QUALITY, "first_ms", "peak_ms"):
            row[name] = None if values is None else values[name]
        rows.append(row)
    if not set(by_run) <= seen or len(rows) != 48 or blocks != Counter({m: 3 for m in MODES}):
        raise ValueError("incomplete series")
    return rows


def summarize(rows):
    """Report each of the four positions, without filling failed observations."""
    groups = defaultdict(list)
    for r in rows:
        groups[(r["trial"], r["mode"], r["position"])].append(r)
    result = []
    for (trial, mode, position), group in groups.items():
        if [v["cycle"] for v in group] != [1, 2, 3]:
            raise ValueError("cycle")
        if type(position) is not int or not 1 <= position <= 4 or mode not in MODES:
            raise ValueError("position")
        arm = ORDERS[trial][position-1]
        if any(v["arm"] != arm or v["measured"] not in (0, 1) for v in group):
            raise ValueError("status")
        n = sum(z["measured"] for z in group)
        row = dict(trial=trial, mode=mode, position=position, arm=arm, measured=n)
        for k in COUNTS:
            row[k] = sum(z[k] for z in group) if n == 3 else None
        for k in (*QUALITY, "first_ms"):
            row[k + "_median"] = median(z[k] for z in group) if n == 3 else None
        result.append(row)
    return result
