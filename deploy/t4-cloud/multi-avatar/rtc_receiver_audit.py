"""Audit the two independent, pre-registered receiver diagnostics."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re

from rtc_receiver_evidence import rate_evidence, wake_evidence
from rtc_repair_burst_audit import artifacts
from rtc_trial_dataset import write_tables, matches_plan
from rtc_voice_experiment import audit

SCHEDULES = {
    "wake_delivery": "2b72714aa5b5813b552438d155a692f8cb92ab619dea621b3ed5fb2519ba26ec",
    "rate_exposure": "1dff34cc2df63722d6b25c7fada24f69d65b05d2f940ba5f59227b8b79586450",
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def registered(source, schedule):
    with schedule.open(encoding="utf-8", newline="") as f:
        plan = list(csv.DictReader(f))
    if (not plan or digest(schedule) != SCHEDULES.get(plan[0].get("feature"))
            or schedule.read_bytes() != (source / "plan.csv").read_bytes()):
        raise ValueError("Unregistered receiver experiment")
    artifacts(source, plan)
    for name, field in (("B.zip", "sha256"), ("sealed/rtc_link_group.py", "link_supervisor"),
                        ("sealed/peizong_voice_test.cjs", "question_file"),
                        ("sealed/rtc_trial_browser.cjs", "browser_file")):
        expected = digest(source / name)
        if any(row[field] != expected for row in plan):
            raise ValueError("Receiver artifact mismatch")
    return plan


def assess(source, slot, attempt):
    enabled = slot["arm"] == "B"
    feature = slot["feature"]
    expected = "matched" if enabled else "off"
    media = (attempt.get("stats") or {}).get("media")
    if feature == "wake_delivery":
        result = attempt.get("result") or {}
        rows = (result.get("probe") or {}).get("wakeTrace")
        diagnostic = result.get("delivery")
        path = source / (attempt["key"] + "-" + slot["mode"] + ".partial")
        if not result and path.is_file():
            partial = json.loads(path.read_bytes())
            rows = partial.get("wakes")
            diagnostic = partial.get("delivery")
        data = wake_evidence(rows, diagnostic, enabled)
        data["playout_windows"] = sum(1 for w in media or ()
                                      if type(w.get("playout_sequence")) is int
                                      and w["playout_sequence"] > 0)
        ok = data["delivery"] == expected and data["playout_windows"] > 0
    elif feature == "rate_exposure":
        data = rate_evidence(media, enabled)
        ok = data["exposure"] == expected
    else:
        raise ValueError("Unexpected receiver experiment")
    data["observer"] = feature
    data["observer_ok"] = int(ok and matches_plan(attempt, slot))
    return {"observer_" + k if not k.startswith("observer") else k: v for k, v in data.items()}


def analyze(source, schedule, *, complete=True):
    plan = registered(source, schedule)
    attempts = [json.loads(s) for s in (source / "ab.jsonl").read_bytes().splitlines()]
    keys = [a.get("key") for a in attempts]
    if (not 0 < len(keys) <= len(plan) or (complete and len(keys) != len(plan))
            or any(not isinstance(k, str) or not re.fullmatch("[0-9a-f]{12}", k) for k in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError("Expected unique ordered receiver attempts")
    plan = plan[:len(keys)]
    tables = audit(source, plan, "WLAN")
    for slot, attempt, row, check in zip(plan, attempts, tables["runs"], tables["checks"], strict=True):
        if slot["meter_arm"] != attempt.get("meter_arm"):
            raise ValueError("Unexpected receiver arm")
        row.update(assess(source, slot, attempt))
        if not row["observer_ok"] and row["status"] == "ok":
            row["status"] = "observer_review"
            check["reason"] = "receiver_evidence"
    if len(keys) > 4 and any(row["status"] != "ok" for row in tables["runs"][:4]):
        raise ValueError("Missing four valid receiver probes")
    return tables


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("schedule", type=Path)
    cli.add_argument("dest", type=Path)
    cli.add_argument("--partial", action="store_true")
    args = cli.parse_args()
    write_tables(analyze(args.source, args.schedule, complete=not args.partial), args.dest)
