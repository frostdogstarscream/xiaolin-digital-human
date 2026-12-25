"""Verify the isolated per-session video repair budget and retain failed attempts."""
import argparse
from collections import defaultdict
import csv
import hashlib
import json
from pathlib import Path
import re

from rtc_repair_burst_audit import artifacts
from rtc_trial_dataset import write_tables
from rtc_voice_experiment import audit

PLAN = "17262bbb808411a205db961ef647fc54394d730cad173fe92789d1d85278c922"
MODES = {"A": "observe", "B": "limit"}
ROUTES = ("ordinary", "calibrated", "calibrated_rate")
BASE = ("nack_requests", "history_misses", "nack_coalesced")
COUNTS = ("first", "repeat", "tcp_repeat", "tcp_bytes", "excess", "excess_bytes", "skipped")
TOTALS = ("windows", "exposed") + COUNTS


def schedule(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != PLAN:
        raise ValueError("Unregistered repair budget schedule")
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def consistent(base, counts, enabled, route):
    requested, missed, coalesced = base
    first, repeat, tcp, size, excess, over, skipped = counts
    return (first + repeat + coalesced + missed == requested
            and excess <= tcp <= repeat and skipped == excess * int(enabled)
            and over <= size and bool(excess) == bool(over)
            and (not size or tcp) and (not tcp or route != "ordinary")
            and (excess != tcp or over == size))


def measure(media, mode, route):
    """All counts refer to pre-send decisions, never to delivered bytes."""
    if mode not in MODES.values() or route not in ROUTES:
        raise ValueError("Unexpected mode or path")
    data = dict(repair_budget=mode, budget_result="missing", budget_windows=len(media))
    if not media:
        return data
    enabled = mode == "limit"
    totals = dict.fromkeys(COUNTS, 0)
    exposed = 0
    fields = ("window", "rtx_limit", *BASE, *("rtx_" + k for k in COUNTS))
    for i, row in enumerate(media, 1):
        if any(type(row.get(k)) is not int or not 0 <= row[k] < 2**53 for k in fields):
            return data
        if row["window"] != i:
            return dict(data, budget_result="order")
        if row["rtx_limit"] != int(enabled):
            return dict(data, budget_result="runtime_switch")
        counts = [row["rtx_" + k] for k in COUNTS]
        if not consistent([row[k] for k in BASE], counts, enabled, route):
            return dict(data, budget_result="contradiction")
        for key, value in zip(COUNTS, counts):
            totals[key] += value
        exposed += int(row["rtx_excess"] > 0)
    data.update({"budget_" + k: v for k, v in totals.items()})
    return dict(data, budget_result="measured", budget_exposed=exposed)


def verify_summary(row, enabled):
    """Recheck the public numeric export before comparing any successful runs."""
    mode = "limit" if enabled else "observe"
    fields = ("nack_requests", "missed", "coalesced", "windows", *("budget_" + k for k in TOTALS))
    if (row.get("repair_budget") != mode or row.get("budget_result") != "measured"
            or row.get("margin_enabled") != "False" or row.get("early_enabled") == "True"
            or row.get("relay_start") or row.get("mode") not in ROUTES
            or any(not re.fullmatch("[0-9]{1,16}", row.get(k) or "") for k in fields)):
        raise ValueError("Missing repair budget evidence " + row["run"])
    requested, missed, coalesced, windows, reported, exposed, *counts = [int(row[k]) for k in fields]
    if (reported != windows or not windows or exposed > min(windows, counts[4])
            or bool(exposed) != bool(counts[4])
            or not consistent([requested, missed, coalesced], counts, enabled, row["mode"])):
        raise ValueError("Contradictory repair budget counters " + row["run"])


def registered(source, plan_path):
    plans = schedule(plan_path)
    if (source / "plan.csv").read_bytes() != plan_path.read_bytes():
        raise ValueError("Mismatched local schedule")
    artifacts(source, plans)
    for name, key in (("B.zip", "sha256"), ("sealed/peizong_voice_test.cjs", "question_file"),
                      ("sealed/rtc_trial_browser.cjs", "browser_file")):
        digest = hashlib.sha256((source / name).read_bytes()).hexdigest()
        if any(plan[key] != digest for plan in plans):
            raise ValueError("Unregistered archive or input")
    return plans


def analyze(source, plan_path, *, complete=True):
    plans = registered(source, plan_path)
    attempts = [json.loads(l) for l in (source / "ab.jsonl").read_bytes().splitlines()]
    keys = [w.get("key") for w in attempts]
    if (not 0 < len(keys) <= len(plans) or (complete and len(keys) != len(plans))
            or any(not isinstance(k, str) or not re.fullmatch("[0-9a-f]{12}", k) for k in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError("Expected unique ordered attempts")
    plans = plans[:len(attempts)]
    tables = audit(source, plans, "WLAN")
    media = defaultdict(list)
    for w in tables["media"]:
        media[w["run"]].append(w)
    for plan, w, row, check in zip(plans, attempts, tables["runs"], tables["checks"], strict=True):
        mode = MODES[plan["arm"]]
        if (plan["repair_budget"] != mode or plan["config"] != "b4slice"
                or w.get("repair_budget") != mode or plan["slice_tcp"] != "1"):
            raise ValueError("Budget switch or slot mismatch")
        stats = w.get("stats") or {}
        peer = (w.get("result") or {}).get("transport") or {}
        samples = media[row["run"]]
        data = measure(samples, mode, plan["mode"])
        if (stats.get("repair_budget") != mode or peer.get("repair_budget") != mode
                or peer.get("slice_tcp") is not True):
            data["budget_result"] = "runtime_switch"
        if len(samples) != row["windows"] or len(samples) != len(stats.get("media") or []):
            data["budget_result"] = "coverage"
        row.update(data)
        if row["status"] == "ok" and data["budget_result"] != "measured":
            row["status"] = "budget_review"
            check["reason"] = "budget_" + data["budget_result"]
    if len(attempts) > 4 and any(r["status"] != "ok" for r in tables["runs"][:4]):
        raise ValueError("Main crossover without valid probes")
    return tables


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "plan", "dest"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    write_tables(analyze(args.source, args.plan), args.dest)
