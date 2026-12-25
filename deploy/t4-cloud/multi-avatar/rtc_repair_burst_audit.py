"""Validate a bounded TURN/TCP retransmit experiment without inferring exposure."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re

from rtc_send_time_audit import verify_package
from rtc_trial_dataset import write_tables
from rtc_voice_experiment import audit


PLAN = "d23e71d4473f7c52012546e8eefea642f294fffe9a3bcc71b0ba3a1da0c668f6"
MODES = {"A": "observe", "B": "yield"}
COUNTERS = ("calls", "tcp", "groups", "yields", "us")
BASE = ("nack_requests", "history_misses", "nack_coalesced")


def schedule(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != PLAN:
        raise ValueError("Unknown repair schedule")
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def artifacts(source, plans):
    verify_package(source, plans)
    expected = {k: hashlib.sha256((source / name).read_bytes()).hexdigest() for k, name in (
        ("controller", "port94c.py"), ("harness", "port.cjs"), ("runner", "run_flash.py"),
        ("transport_sha256", "sealed/rtc_transport.py"))}
    if any(row.get(k) != h for row in plans for k, h in expected.items()):
        raise ValueError("Unregistered controller or source")


def bursts(media, mode, route):
    """Calls may straddle snapshots. Compare completed repairs to cumulative hits."""
    if mode not in MODES.values() or route not in ("ordinary", "calibrated"):
        raise ValueError("Unknown switch or route")
    enabled = mode == "yield"
    out = dict(repair_burst=mode, burst_result="missing", burst_windows=len(media),
               burst_triggered_windows=None, burst_peak_us=None,
               **{"burst_" + k: None for k in COUNTERS})
    if not media:
        return out
    counts = dict.fromkeys(COUNTERS, 0)
    hits = active = peak = 0
    fields = [*BASE, "rtx_burst_enabled", *("rtx_burst_" + k for k in COUNTERS)]
    for row in media:
        if any(type(row.get(k)) is not int or not 0 <= row[k] < 2**53 for k in fields):
            return out
        if row["rtx_burst_enabled"] != int(enabled):
            return dict(out, burst_result="runtime_switch")
        requested, missed, skipped = (row[k] for k in BASE)
        calls, tcp, groups, yields, wait = (row["rtx_burst_" + k] for k in COUNTERS)
        if (missed + skipped > requested or tcp > calls or yields != groups * int(enabled)
                or (not enabled and wait) or (route == "ordinary" and tcp)):
            return dict(out, burst_result="contradiction")
        for k in COUNTERS:
            counts[k] += row["rtx_burst_" + k]
        hits += requested - missed - skipped
        active += int(groups > 0)
        peak = max(peak, wait)
        if (counts["calls"] > hits or counts["groups"] * 8 > counts["tcp"]
                or (counts["us"] and not counts["yields"])):
            return dict(out, burst_result="contradiction")
    out.update({"burst_" + k: v for k, v in counts.items()})
    out.update(burst_triggered_windows=active, burst_peak_us=peak,
               burst_result="measured" if counts["calls"] == hits else "incomplete")
    return out


def measure_runtime(stats, peer, mode, route, windows):
    """Keep a missing browser report distinct from a contradictory switch."""
    data = bursts(stats.get("media") or [], mode, route)
    observed = (stats.get("repair_burst"), peer.get("repair_burst"), peer.get("slice_tcp"))
    if any(v is not None and v != mode for v in observed[:2]) or (
            observed[2] is not None and observed[2] is not True):
        data["burst_result"] = "runtime_switch"
    elif any(v is None for v in observed) and data["burst_result"] != "runtime_switch":
        data["burst_result"] = "runtime_missing"
    if data["burst_windows"] != windows:
        data["burst_result"] = "coverage"
    return data


def analyze(source, plan_path, *, complete=True):
    plans = schedule(plan_path)
    if (source / "plan.csv").read_bytes() != plan_path.read_bytes():
        raise ValueError("Different controller schedule")
    artifacts(source, plans)
    attempts = [json.loads(l) for l in (source / "ab.jsonl").read_bytes().splitlines()]
    keys = [w.get("key") for w in attempts]
    if (not 0 < len(keys) <= len(plans) or (complete and len(keys) != len(plans))
            or any(not isinstance(k, str) or not re.fullmatch("[0-9a-f]{12}", k) for k in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError("Expected unique, ordered attempts")
    plans = plans[:len(attempts)]
    tables = audit(source, plans, "WLAN")
    for plan, w, row, check in zip(plans, attempts, tables["runs"], tables["checks"], strict=True):
        mode = MODES[plan["arm"]]
        if (plan["repair_burst"] != mode or plan["config"] != "b4slice"
                or w.get("repair_burst") != mode or plan["slice_tcp"] != "1"):
            raise ValueError("Repair mode or slot mismatch")
        stats = w.get("stats") or {}
        peer = (w.get("result") or {}).get("transport") or {}
        data = measure_runtime(stats, peer, mode, plan["mode"], row["windows"])
        row.update(data)
        if row["status"] == "ok" and data["burst_result"] != "measured":
            row["status"] = "burst_review"
            check["reason"] = "burst_" + data["burst_result"]
    if len(attempts) > 2 and any(r["status"] != "ok" for r in tables["runs"][:2]):
        raise ValueError("Main crossover without valid probes")
    return tables


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "plan", "dest"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--partial", action="store_true")
    args = parser.parse_args()
    write_tables(analyze(args.source, args.plan, complete=not args.partial), args.dest)
