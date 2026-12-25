"""Associate each observed Flash outlier with a comparable, measured reply.

This is an offline, descriptive audit. A play notice precedes neither the
server transmission nor the measured sound by a fixed amount. Keep the
signed residual and never infer causality from a long interval alone.
"""
import argparse
from collections import defaultdict
import csv
import math
from pathlib import Path

import rtc_latency as latency


MODES = {"ordinary": ("direct_udp", 6), "relay": ("turn_udp", 3),
         "relay_tcp": ("turn_tcp", 3), "calibrated": ("turn_tcp", 3),
         "calibrated_rate": ("turn_tcp", 3)}
PARTS = ("stop", "create", "after_create", "render", "after_notice")
OUTPUT = ("batch", "slot", "phase", "arm", "mode", "turn", "status", "reason", "sound",
          "p95", "over3s", *PARTS, "residual", "wire_create", "wire_gap", "wire_pcm",
          "queue", "loop", "clock", "peers", "reference", "base_ms", "extra_ms",
          *("delta_" + key for key in PARTS), "delta_residual", "largest",
          "faster_peers", "agreeing_peers", "unanimous")


def same_path(r, route):
    if (r["protocol"] != "udp" or r["route_before"] != "12" or r["route_after"] != "12"
            or r["route_ok"] != "1"):
        return False
    if route == "direct_udp":
        return r["ice"] in ("host", "srflx", "prflx") and not r["relay"]
    return r["ice"] == "relay" and route == "turn_" + r["relay"]


def clock_reason(t):
    if t["trace"] != "ok":
        return "trace"
    if t["residual_over30"]:
        return "residual"
    if any(abs(t[source] - t[reported]) > 3 for source, reported in
           (("wire_create", "create"), ("wire_gap", "after_create"), ("wire_pcm", "model"))):
        return "disagree"
    return ""


def largest(row, ref):
    changes = {k: row[k] - ref[k] for k in PARTS}
    high = max(changes.values())
    winners = [k for k in PARTS if changes[k] == high]
    if row["sound"] <= ref["sound"] or high <= 0:
        return "none"
    return winners[0] if len(winners) == 1 else "tie"


def compare(row, peers):
    """Choose the lower median of *other* valid replies at this same position."""
    options = sorted((x for x in peers if x["slot"] != row["slot"]),
                     key=lambda x: (x["sound"], x["slot"]))
    row["peers"] = len(options)
    if row["reason"]:
        return
    if len(options) < 3:
        row["reason"] = "sparse"
        return
    ref = options[(len(options)-1)//2]
    extra = row["sound"] - ref["sound"]
    changes = {k: row[k] - ref[k] for k in PARTS}
    # Integer clocks can round the two model sub-intervals independently.
    row.update(reference=ref["slot"], base_ms=ref["sound"], extra_ms=extra,
               delta_residual=extra - sum(changes.values()))
    for k, value in changes.items():
        row["delta_" + k] = value
    label = largest(row, ref)
    votes = [largest(row, sample) for sample in options]
    row.update(largest=label, faster_peers=sum(x["sound"] < row["sound"] for x in options),
               agreeing_peers=votes.count(label) if label in PARTS else 0,
               unanimous=int(label in PARTS and all(tag == label for tag in votes)))


def analyze(batch, plan, runs, turns, voices):
    if len(runs) != len(plan):
        raise ValueError("Missing planned attempts")
    tries, details, _ = latency.inspect(batch, runs, turns, voices)
    attempts, observations = [], []
    counts = defaultdict(list)
    by_slot = defaultdict(list)
    for t in details:
        by_slot[t["slot"]].append(t)
    valid = defaultdict(list)
    for p, r, trial in zip(plan, runs, tries):
        if (any(p[k] != r[k] for k in ("slot", "mode", "block", "build", "arm", "model", "config"))
                or p["model"] != latency.MODEL):
            raise ValueError("Different test condition or order")
        phase = latency.label(p["phase"])
        if not p["question_file"] or not p["config"]:
            raise ValueError("Missing scenario identity")
        group = dict(batch=batch, slot=r["slot"], phase=phase, mode=r["mode"],
                     arm=r["arm"], status=r["status"])
        reason = ""
        if phase == "diagnostic":
            reason = "diagnostic"
        elif r["mode"] not in MODES:
            reason = "other_script"
        elif not trial["complete"] or r["released"] != "True" or r["overflow"] != "0":
            reason = "incomplete"
        else:
            route, length = MODES[p["mode"]]
            if (p["required_route"] != route or not same_path(r, route)
                    or latency.number(p["questions"], integer=True) != length
                    or trial["questions"] != length):
                raise ValueError("Unexpected route or script")
            if trial["server_only"] or trial["missing_traces"]:
                reason = "trace_count"
        attempts.append(dict(group, turns=trial["questions"], reason=reason))
        for t in by_slot[r["slot"]]:
            # Strictly within one locked plan, arm, actual path and question position.
            cohort = (phase, p["mode"], p["arm"], p["build"], p["question_file"],
                      p["config"], r.get("profile", ""), r["browser"], r["material"], r["lip"])
            key = cohort + (t["turn"],)
            row = {k: t[k] for k in OUTPUT if k in t}
            excluded = reason or clock_reason(t)
            row.update(phase=phase, reason=excluded, p95=None if reason else 0)
            observations.append((key, row))
            # Keep the original first sound distribution even when subdivision is uncertain.
            if not reason:
                counts[cohort].append(row)
            if not excluded:
                valid[key].append(row)
    for group in counts.values():
        ordered = sorted(group, key=lambda t: (t["sound"], t["slot"], t["turn"]))
        ordered[math.ceil(.95 * len(ordered))-1]["p95"] = 1
    for key, row in observations:
        compare(row, valid[key])
    return attempts, [r for _, r in observations]


def audit(batch, locked, directory):
    with locked.open(encoding="utf-8-sig", newline="") as stream:
        plan = list(csv.DictReader(stream))
    return analyze(batch, plan, *(latency.read(directory, name) for name in ("runs", "turns", "voice")))


def export(attempts, rows, dest):
    paths = (dest / "attempts.csv", dest / "turns.csv")
    if not attempts or not rows or any(p.exists() for p in paths):
        raise ValueError("Expected nonempty input and new reports")
    dest.mkdir(parents=True, exist_ok=True)
    for path, columns, source in zip(paths, (tuple(attempts[0]), OUTPUT), (attempts, rows)):
        with path.open("x", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, columns, lineterminator="\n")
            writer.writeheader()
            writer.writerows(source)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--trial", action="append", nargs=3, required=True,
                        metavar=("LABEL", "LOCKED_CSV", "DIRECTORY"))
    args = parser.parse_args()
    if len(set(x[0] for x in args.trial)) != len(args.trial):
        parser.error("use distinct trial labels")
    attempts, rows = [], []
    for name, plan_path, root in args.trial:
        a, t = audit(name, Path(plan_path), Path(root))
        attempts.extend(a)
        rows.extend(t)
    export(attempts, rows, args.dest)
