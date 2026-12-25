"""Bound live bytes at the two Opus sites, even when they fall below the top 96.

This is an offline reader of the anonymous allocation tables. It neither samples
memory nor changes the WebRTC worker. Only compare like-for-like pinned builds.
"""
import csv
import re
from pathlib import Path

from rtc_allocation_probe import FILES, STEPS
from rtc_allocation_summary import summarize


def bound(records):
    samples, _, _ = summarize(records)
    if len(samples) != len(STEPS):
        raise ValueError("Expected the complete allocation timeline")
    out = []
    for sample, record in zip(samples, records, strict=True):
        rows = record["sites"]
        if rows != sorted(rows, key=lambda v: (-v[2], v[0], v[1])):
            raise ValueError("Unordered allocation sample")
        hidden = sample["site_count"] - len(rows)
        cutoff = rows[-1][2] if hidden else 0
        remainder = sample["other_bytes"]
        blocks = sample["other_blocks"]
        if ((not hidden and (remainder or blocks)) or remainder > hidden * cutoff
                or blocks < hidden):
            raise ValueError("Inconsistent allocation remainder")
        found = {n: size for module, n, size, _ in rows
                 if module == FILES.index("opus.py") and n in (60, 61)}
        # The two hidden sites share the remainder. Neither can exceed the
        # last entry in a correctly ordered top-N sample.
        lower = sum(found.values())
        upper = lower + min(remainder, min(hidden, 2 - len(found)) * cutoff)
        out.append(dict(index=sample["index"], elapsed_ms=sample["elapsed_ms"],
                        line60=found.get(60), line61=found.get(61),
                        hidden_sites=hidden, cutoff_bytes=cutoff,
                        lower_bytes=lower, upper_bytes=upper,
                        min_delta=lower - out[0]["upper_bytes"] if out else 0,
                        max_delta=upper - out[0]["lower_bytes"] if out else 0))
    return out


def read_int(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal() or len(value) > 16:
        raise ValueError("Expected unsigned integer")
    return int(value)


def analyze(root):
    def rows(name):
        with (root / f"avatar-engine-rtc-{name}.csv").open(encoding="utf-8-sig", newline="") as f:
            yield from csv.DictReader(f)

    # Validate keys before joining the long tables. Never carry IDs or
    # unrecognized source strings through to the derived report.
    runs = {}
    for r in rows("runs"):
        slot, run = r["slot"], r["run"]
        if (not re.fullmatch(r"F[0-9]{2}", slot) or not re.fullmatch(r"[0-9a-f]{12}-memory", run) or run in runs
                or slot in runs.values() or r["mode"] != "memory"
                or read_int(r["memory_samples"]) != len(STEPS)):
            raise ValueError("Unexpected allocation trial")
        runs[run] = slot
    if not runs:
        raise ValueError("No allocation trials")
    records = {run: [] for run in runs}
    for row in rows("allocation-samples"):
        run = row.pop("run")
        if run not in records:
            raise ValueError("Unknown allocation trial")
        sample = {k: read_int(v) for k, v in row.items()}
        records[run].append(dict(sample, sites=[]))
    for row in rows("allocation-sites"):
        run = row["run"]
        index = read_int(row["index"])
        if run not in records or index >= len(records[run]):
            raise ValueError("Unknown allocation sample")
        records[run][index]["sites"].append([FILES.index(row["module"]), read_int(row["line"]),
                                             read_int(row["size"]), read_int(row["blocks"])])
    return [dict(slot=runs[run], **v) for run, timeline in records.items() for v in bound(timeline)]


def export(root, destination):
    data = analyze(root)
    with destination.open("x", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=tuple(data[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(data)
    return data


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    export(args.directory, args.output)
