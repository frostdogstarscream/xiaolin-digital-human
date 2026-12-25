"""Reconcile frozen intervals without guessing their timing or changing trial verdicts."""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
import argparse
import csv
import gzip
import json
import re

COUNTERS = ("freeze_first", "freeze_total", "freeze_total_ms", "feedback_withheld")


def natural(value, limit):
    return type(value) is int and 0 <= value <= limit


def valid_window(row):
    return (
        natural(row.get("window_ms"), 4000)
        and row["window_ms"] >= 250
        and natural(row.get("freezeCount"), 10000)
        and natural(row.get("freeze_ms"), 60000)
    )


def number(value):
    if natural(value, 10**12):
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value):
        return int(value)
    return None


def segments(windows):
    """Give lower bounds on unarchived deltas up to the last observed checkpoint.

    There is no inference across a cut or after the last checkpoint. In particular
    a hidden interval cannot be attached to the queue state of the next window.
    """
    gaps = []
    prior = None
    last_meter = None
    seen, chains = 0, 0
    degraded = False
    for position, row in enumerate(windows, 1):
        has_trace = any(k in row for k in COUNTERS)
        if not has_trace:
            # A partial sample is a boundary. There is no trusted interval
            # before the next checkpoint when that sample has no sequence.
            prior = None
            degraded = True
            continue
        ep = row.get("playout_epoch")
        seq = row.get("playout_sequence")
        first, count, duration, held = (row.get(k) for k in COUNTERS)
        if (
            not valid_window(row)
            or type(row.get("playout_meter")) is not int
            or row["playout_meter"] != 1
            or not natural(ep, 10**6)
            or ep < 1
            or not natural(seq, 10**7)
            or seq < 2
            or not natural(first, seq)
            or first < 2
            or not natural(held, seq - first)
            or not natural(count, 10000 * (seq - first + 1))
            or not natural(duration, 60000 * (seq - first + 1))
        ):
            raise ValueError("Invalid checkpoint")
        if last_meter and (ep, seq) <= last_meter:
            raise ValueError("Nonmonotonic meter")
        continuing = prior is not None and (ep, first) == prior[:2]
        if continuing:
            _, _, last, old_count, old_duration, old_held = prior
        else:
            if last_meter and ep == last_meter[0] and first <= last_meter[1]:
                raise ValueError("Overlapping checkpoints")
            last, old_count, old_duration, old_held = first - 1, 0, 0, 0
            chains += 1
            if first != 2 or chains != 1:
                degraded = True
        missing = seq - last - 1
        skipped = held - old_held
        n = count - old_count - row["freezeCount"]
        ms = duration - old_duration - row["freeze_ms"]
        if (
            not natural(skipped, missing)
            or not natural(n, missing * 10000)
            or not natural(ms, missing * 60000)
        ):
            raise ValueError("Checkpoint does not reconcile")
        if missing:
            # Only a withheld row has a known location of omission. A send
            # attempt may be absent at any point on its path to disk.
            if not continuing and position > 1 and prior is None:
                raise ValueError("Ambiguous interval across a missing checkpoint")
            gaps.append(
                dict(
                    epoch=ep,
                    first=last + 1,
                    last=seq - 1,
                    windows=missing,
                    withheld=skipped,
                    submitted_unmatched=missing - skipped,
                    unseen_count=n,
                    unseen_ms=ms,
                )
            )
        seen += 1
        prior = (ep, first, seq, count, duration, held)
        last_meter = ep, seq
    if not seen:
        return {"trace": "absent"}, []
    status = dict(trace="partial" if degraded else "observed", segments=chains, checkpoints=seen)
    for key in ("windows", "withheld", "submitted_unmatched", "unseen_count", "unseen_ms"):
        status["missing" if key == "windows" else key] = sum(g[key] for g in gaps)
    return status, gaps


def compare(run, raw):
    windows = [w for w in raw if not w.get("tx_final")]
    browser, elapsed = (number(run.get(k)) for k in ("freezes", "freeze_ms"))
    out = dict(browser_count=browser, browser_ms=elapsed, recorded=len(windows))
    expected = list(range(1, len(windows) + 1))
    if (
        any(not natural(w.get("window"), 10**8) for w in windows)
        or [w["window"] for w in windows] != expected
        or any(w.get("tx_final") for w in raw[:-1])
    ):
        out["coverage"] = "invalid_order"
    elif not windows:
        out["coverage"] = "empty"
    elif not all(valid_window(w) for w in windows):
        out["coverage"] = "incomplete"
    else:
        n = sum(w["freezeCount"] for w in windows)
        ms = sum(w["freeze_ms"] for w in windows)
        out.update(server_count=n, server_ms=ms, measured_ms=sum(w["window_ms"] for w in windows))
        if run.get("status") != "ok" or None in (browser, elapsed):
            out["coverage"] = "no_completed_summary"
        else:
            out.update(coverage="comparable", delta_count=browser - n, delta_ms=elapsed - ms)
    if out["coverage"] == "invalid_order":
        return dict(out, trace="invalid"), []
    try:
        info, gaps = segments(windows)
    except ValueError:
        return dict(out, trace="invalid"), []
    return dict(out, **info), gaps


FIELDS = [
    "series",
    "index",
    "coverage",
    "browser_count",
    "browser_ms",
    "recorded",
    "measured_ms",
    "server_count",
    "server_ms",
    "delta_count",
    "delta_ms",
    "trace",
    "segments",
    "checkpoints",
    "missing",
    "withheld",
    "submitted_unmatched",
    "unseen_count",
    "unseen_ms",
]
GAP_FIELDS = [
    "series",
    "index",
    "epoch",
    "first",
    "last",
    "windows",
    "withheld",
    "submitted_unmatched",
    "unseen_count",
    "unseen_ms",
]


def audit(dirs):
    totals, intervals = [], []
    known = {}
    for d in sorted(map(Path, dirs)):
        if not re.fullmatch(r"rtc-b[0-9]+(?:-[a-z0-9]+)*", d.name):
            raise ValueError("Unknown study label")
        media = defaultdict(list)
        with gzip.open(d / "media.jsonl.gz", "rt", encoding="utf8") as handle:
            for line in handle:
                row = json.loads(line)
                media[row["run"]].append(row)
        with (d / "avatar-engine-rtc-runs.csv").open(encoding="utf-8-sig", newline="") as handle:
            runs = list(csv.DictReader(handle))
        if set(media) - {r["run"] for r in runs}:
            raise ValueError("Orphan media records")
        for i, row in enumerate(runs, 1):
            key = row["run"]
            if not key:
                raise ValueError("Missing run identifier")
            windows = media[key]
            if key in known:
                if known[key] != (row, windows):
                    raise ValueError("Conflicting duplicate run")
                continue
            known[key] = row, windows
            result, gaps = compare(row, windows)
            # Identifiers, config strings and free text are not exported.
            totals.append(dict(series=d.name, index=i, **result))
            intervals.extend(dict(series=d.name, index=i, **g) for g in gaps)
    return totals, intervals


def write(dirs, dest):
    result, gaps = audit(dirs)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for name, fields, records in (("counts", FIELDS, result), ("intervals", GAP_FIELDS, gaps)):
        with (dest / (name + ".csv")).open("x", encoding="utf8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
            w.writeheader()
            w.writerows(records)
    return Counter(r["coverage"] for r in result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("studies", type=Path, nargs="+")
    args = parser.parse_args()
    print(dict(write(args.studies, args.output)))
