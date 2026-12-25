"""Flag sustained low received video bitrate without changing any trial verdict."""
import argparse
import csv
import gzip
import json
from pathlib import Path
import re

from rtc_start_quality import COUNT, startup


def blocks(windows):
    """Process disjoint groups on the original sequence. Never rebase a gap."""
    for index, row in enumerate(windows, 1):
        if type(row.get("window")) is not int or row["window"] != index:
            raise ValueError("media window sequence")
    for offset in range(0, len(windows), COUNT):
        batch = windows[offset:offset + COUNT]
        info = dict(first=offset + 1, last=offset + len(batch), evidence="partial",
                    span_ms=None, mean_kbps=None, low=None, decoded_fps=None,
                    freezes=None, low_smooth=None)
        if len(batch) == COUNT:
            # The startup predicate takes a one-based sequence. Renumber only
            # the private copy of a complete block after checking all indices.
            local = [dict(row, window=i) for i, row in enumerate(batch, 1)]
            result = startup(local)
            for field in ("evidence", "span_ms", "mean_kbps", "low"):
                info[field] = result[field]
            if result["evidence"] == "ok":
                span = result["span_ms"]
                decoded = result["decoded"]
                info["decoded_fps"] = round(decoded * 1000 / span, 3)
                counts = [r.get("freezeCount") for r in batch]
                if all(type(n) is int and n >= 0 for n in counts):
                    info["freezes"] = sum(counts)
                    info["low_smooth"] = int(
                        result["low"] and not info["freezes"] and decoded * 1000 >= 49 * span)
        yield info


def summarize(windows, observations):
    """Duration denominators include only complete blocks with sender evidence."""
    eligible = [r for r in observations if r["low"] is not None]
    low = [r for r in eligible if r["low"]]
    known = [r for r in low if r["low_smooth"] is not None]
    chain = longest = 0
    for row in observations:
        chain = chain + row["span_ms"] if row["low"] else 0
        longest = max(longest, chain)
    later = [r for r in eligible if r["first"] > 1]
    return dict(windows=len(windows), partial=len(windows) % COUNT,
                unknown=len(windows) // COUNT - len(eligible),
                measured=len(eligible), measured_ms=sum(r["span_ms"] for r in eligible),
                first_low=observations[0]["low"] if observations else None,
                later_low=sum(r["low"] for r in later) if later else None,
                low=len(low) if eligible else None,
                low_ms=sum(r["span_ms"] for r in low) if eligible else None,
                longest_ms=longest if eligible else None,
                low_missing_freeze=len(low) - len(known) if eligible else None,
                low_smooth=sum(r["low_smooth"] for r in known) if known else None)


def audit(runs, media):
    """Keep the run order, including failed and empty attempts, without exporting IDs."""
    groups = {r["run"]: [] for r in runs}
    if not groups or len(groups) != len(runs) or any(not k for k in groups):
        raise ValueError("ambiguous run index")
    if len(set(r["slot"] for r in runs)) != len(runs):
        raise ValueError("reused slot")
    for row in media:
        if row.get("run") not in groups:
            raise ValueError("unregistered media")
        groups[row["run"]].append(row)

    summary, details = [], []
    for run in runs:
        key = run["slot"]
        if not re.fullmatch("[A-Z][0-9]{2,3}", key):
            raise ValueError("expected anonymous slot")
        group = groups[run["run"]]
        count = run.get("windows")
        if count not in (None, "") and str(len(group)) != str(count):
            raise ValueError("incomplete archive")
        items = list(blocks(group))
        summary.append(dict(slot=key, **summarize(group, items)))
        details.extend(dict(slot=key, **item) for item in items)
    return summary, details


def export(root, dest):
    with (root / "avatar-engine-rtc-runs.csv").open(encoding="utf-8-sig", newline="") as f:
        runs = list(csv.DictReader(f))
    with gzip.open(root / "media.jsonl.gz") as f:
        result = audit(runs, map(json.loads, f))
    dest.mkdir(parents=True, exist_ok=False)
    for name, table in zip(("exposure", "blocks"), result):
        if table:
            with (dest / (name + ".csv")).open("x", encoding="utf8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(table[0]), lineterminator="\n")
                w.writeheader()
                w.writerows(table)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    export(args.root, args.dest)
