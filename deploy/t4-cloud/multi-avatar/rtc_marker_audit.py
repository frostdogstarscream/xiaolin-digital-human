"""Run the paired TURN/TCP probe audit on a sealed, disposable test archive."""

import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import re

import rtc_marker_intervals as marker
from rtc_trial_dataset import write_tables
from rtc_voice_experiment import audit


PLAN = "72ccb3e2559f2fea1b91a6bd6528b2d244bc8483a122baeb541fd362739e1962"
WRITE_PLAN = "a736f5b33182e492e5e0a34c2726ae70435e39ba76ed80a4489637cb46d14fa6"
FILES = dict(
    marker_meter="sealed/receiver.py",
    runner="run_flash.py",
    controller="port94c.py",
    harness="port.cjs",
    marker_sampler="sealed/rtc_trial_sampler.py",
    marker_voice="sealed/rtc_trial_voice.py",
    browser_file="sealed/rtc_trial_browser.cjs",
    question_file="sealed/peizong_voice_test.cjs",
    sha256="B.zip",
)


def schedule(path):
    digest = sha256(path.read_bytes()).hexdigest()
    if digest not in (PLAN, WRITE_PLAN):
        raise ValueError("Changed marker trial schedule")
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if len(rows) != 26 or "".join(p["arm"] for p in rows) != "AB" + "ABBA" * 6:
        raise ValueError("Unexpected marker trial order")
    if digest == WRITE_PLAN:
        original = path.with_name("avatar-engine-rtc-b477-locked.csv")
        if sha256(original.read_bytes()).hexdigest() != PLAN:
            raise ValueError("Invalid original plan")
        first = schedule(original)
        if any(r != dict(o, slot="H" + o["slot"][1:], block="H" + o["block"][1:])
               for r, o in zip(rows, first, strict=True)):
            raise ValueError("Unexpected repeat trial")
    return rows


def artifacts(source, plans):
    for k, v in FILES.items():
        target = source / v
        if target.is_symlink() or target.resolve().parent not in (
            source.resolve(),
            source.resolve() / "sealed",
        ):
            raise ValueError("Unexpected path")
        h = sha256(target.read_bytes()).hexdigest()
        if any(r.get(k) != h for r in plans):
            raise ValueError("Unregistered marker source " + v)


def summary(attempt, plan, *, check_written=False):
    flag = attempt.get("marker_flag")
    active = int(plan["arm"] == "B")
    if (
        type(flag) is not int
        or flag != active
        or plan["marker_flag"] != str(active)
        or attempt.get("reader_probe") != plan["marker_meter"]
    ):
        raise ValueError("Unverified marker setting")
    try:
        report, timeline = marker.observe(attempt, bool(active), check_written=check_written)
    except (KeyError, IndexError, ValueError, TypeError, AttributeError):
        return dict(marker_flag=active, marker_status="incomplete", reader_verified=0), []
    status = report.pop("status")
    n = report.pop("matched", None)
    frames = report.pop("frames", None)
    coverage = report.pop("coverage", None)
    pending = report.pop("pending", None)
    details = dict(
        marker_flag=active,
        marker_status=status,
        reader_verified=1,
        marker_matched=n,
        marker_callbacks=frames,
        marker_coverage=coverage,
        marker_pending=pending,
        marker_intervals=len(timeline) if active else None,
        marker_clean=sum(r["status"] == "measured" for r in timeline) if active else None,
        **report,
    )
    return details, timeline


def usable(row):
    if (
        row.get("status") != "ok"
        or row.get("marker_status") != ("measured" if row.get("arm") == "B" else "absent")
        or row.get("reader_verified") != 1
        or row.get("reader_limit") != 65536
        or row.get("reader_readout") != row.get("link_bytes")
        or row.get("tcp_reason") != "consistent"
        or row.get("wake_status") != "on_time"
        or not row.get("released")
        or not row.get("route_ok")
        or row.get("relay") != "tcp"
        or row.get("ice") != "relay"
        or row.get("route_before") != 12
        or row.get("route_after") != 12
        or row.get("questions") != 3
        or row.get("head_tail") != 3
        or not row.get("speech")
        or row.get("speech") != row.get("aligned")
    ):
        return False
    if row["arm"] == "B":
        return (
            row.get("marker_callbacks") == row.get("frames")
            and (row.get("marker_clean") or 0) >= 100
            and row["marker_clean"] >= 0.70 * row["marker_intervals"]
        )
    return row.get("arm") == "A"


def analyze(source, plan, *, complete=True):
    slots = schedule(plan)
    check_written = sha256(plan.read_bytes()).hexdigest() == WRITE_PLAN
    if (source / "plan.csv").read_bytes() != plan.read_bytes():
        raise ValueError("Changed local schedule")
    artifacts(source, slots)
    attempts = [json.loads(line) for line in (source / "ab.jsonl").read_bytes().splitlines()]
    ids = [w.get("key") for w in attempts]
    if (
        not 0 < len(ids) <= len(slots)
        or complete
        and len(ids) != len(slots)
        or any(not isinstance(k, str) or not re.fullmatch("[a-f0-9]{12}", k) for k in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("Missing or repeated session")
    slots = slots[: len(ids)]
    tables = audit(source, slots, "WLAN")
    pairs = []
    for slot, w, r, c in zip(slots, attempts, tables["runs"], tables["checks"], strict=True):
        stats, rows = summary(w, slot, check_written=check_written)
        r.update(stats)
        if r["status"] == "ok" and not usable(r):
            c["reason"] = "marker_review"
            r["status"] = "marker_review"
        pairs.extend(dict(slot=slot["slot"], **x) for x in rows)
    if len(slots) > 2 and not all(usable(r) for r in tables["runs"][:2]):
        raise ValueError("Missing probe evidence")
    return tables, pairs


def write_pairs(rows, path):
    fields = list(dict.fromkeys(k for r in rows for k in r)) or ["slot", "frame", "status"]
    with path.open("x", encoding="utf8", newline="") as out:
        w = csv.DictWriter(out, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for entry in ("source", "plan", "dest"):
        p.add_argument(entry, type=Path)
    args = p.parse_args()
    tables, rows = analyze(args.source, args.plan)
    write_tables(tables, args.dest)
    write_pairs(rows, args.dest / "marker-intervals.csv")
