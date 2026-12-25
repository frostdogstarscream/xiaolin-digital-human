"""Separate speech recognition, audible starts and WebRTC reception counters.

Inputs are already redacted CSVs. The interval sampler and the call's two
snapshots use different boundaries. They are never added or imputed.
"""
import argparse
from collections import Counter, defaultdict
import csv
from pathlib import Path
import re


FIELDS = ("series", "index", "path", "scope", "questions", "input_complete",
          "audible_starts", "audio_lost", "concealed", "reception", "samples",
          "interval_concealed", "interval_peak", "interval_accelerated", "partial")
MODEL = "qwen-audio-3.1-realtime-flash"


def count(value):
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,16}", value):
        value = int(value)
    return value if type(value) is int and 0 <= value < 2**53 else None


def route(row):
    if (count(row.get("route_ok")) != 1 or count(row.get("peer_stable")) != 1
            or count(row.get("route_before")) != 12 or count(row.get("route_after")) != 12
            or row.get("protocol") != "udp"):
        return "unknown"
    if row.get("ice") in ("host", "prflx", "srflx") and not row.get("relay"):
        return "direct"
    if row.get("ice") != "relay":
        return "unknown"
    if row.get("relay") == "udp":
        return "turn_udp"
    if row.get("relay") == "tcp":
        if row.get("mode") == "calibrated" and row.get("profile") == "tcp6-stall300-period6":
            return "calibrated"
        if row.get("mode") == "relay_tcp":
            return "turn_tcp"
        return "other_tcp"
    return "unknown"


def classify(row, samples):
    n, lost, concealed = (count(row.get(k)) for k in ("questions", "audio_lost", "concealed"))
    path = route(row)
    edges = bool(n and all(count(row.get(k)) == n for k in ("shape_checks", "head_tail")))
    voice = bool(n and all(count(row.get(k)) == n for k in ("observed", "metered"))
                 and count(row.get("probe_gaps")) == 0)
    if (row.get("status") != "ok" or (row.get("released") is not True and row.get("released") != "True")
            or count(row.get("parallel")) != 0):
        scope = "session"
    elif (row.get("model") != MODEL or count(row.get("entry")) != 6445 or path == "unknown"
          or not count(row.get("audio_bytes"))):
        scope = "unverified"
    elif not edges or not voice:
        scope = "speech"
    elif lost is None or concealed is None:
        scope = "counters"
    else:
        scope = "observed"
    outcome = "unknown"
    if lost is not None and concealed is not None:
        if lost:
            outcome = "both" if concealed else "loss_only"
        else:
            outcome = "concealed_only" if concealed else "neither"
    if any(count(s.get("sample")) != i for i, s in enumerate(samples, 1)):
        raise ValueError("Receiver samples are duplicated or out of sequence")
    amounts = [count(s.get("concealed")) for s in samples]
    removed = [count(s.get("accelerated")) for s in samples]
    def add(values):
        return sum(values) if values and None not in values else None
    return dict(path=path, scope=scope, questions=n, input_complete=int(edges),
                audible_starts=int(voice), audio_lost=lost, concealed=concealed,
                reception=outcome, samples=len(samples), interval_concealed=add(amounts),
                interval_peak=max(amounts) if amounts and None not in amounts else None,
                interval_accelerated=add(removed),
                partial=int(not samples or None in amounts or None in removed))


def read_table(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = csv.DictReader(f)
        if not rows.fieldnames or len(set(rows.fieldnames)) != len(rows.fieldnames):
            raise ValueError("Missing or duplicate column")
        for row in rows:
            if None in row or None in row.values() or not row.get("run"):
                raise ValueError("Incomplete receiver record")
            yield row


def audit(dirs):
    records, known = [], {}
    labels = {}
    for root in sorted(map(Path, dirs)):
        if not re.fullmatch(r"(?:rtc|voice)-b[0-9]+(?:-[a-z0-9]+)*", root.name):
            raise ValueError("Unexpected study label")
        if labels.setdefault(root.name, root.resolve()) != root.resolve():
            raise ValueError("Ambiguous study label")
        periods = defaultdict(list)
        jitter = root / "avatar-engine-rtc-jitter.csv"
        if jitter.exists():
            for sample in read_table(jitter):
                periods[sample["run"]].append(sample)
        runs = list(read_table(root / "avatar-engine-rtc-runs.csv"))
        if periods.keys() - {r["run"] for r in runs}:
            raise ValueError("Unattributed receiver samples")
        for i, row in enumerate(runs, 1):
            key = row["run"]
            values = periods[key]
            if key in known:
                if known[key] != (row, values):
                    raise ValueError("Conflicting copies of a session")
                continue
            known[key] = row, values
            records.append(dict(series=root.name, index=i, **classify(row, values)))
    return records


def write(dirs, dest):
    records = audit(dirs)
    with Path(dest).open("x", encoding="utf8", newline="") as stream:
        out = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator="\n")
        out.writeheader()
        out.writerows(records)
    return Counter(r["scope"] for r in records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("studies", type=Path, nargs="+")
    args = parser.parse_args()
    print(dict(write(args.studies, args.output)))
