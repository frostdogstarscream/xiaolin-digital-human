"""Read-only, flow-local ordering for the two controlled TURN receiver studies.

The reader has a relative monotonic clock. The server has its own timestamps.
Never subtract one from the other or infer a packet loss time from feedback.
"""
import argparse
from collections import Counter
import csv
import json
from math import isfinite
from pathlib import Path
import re

from rtc_pressure_events import classify
from rtc_pressure_summary import validate


def number(value, *, integer=True):
    if (type(value) not in ((int,) if integer else (float, int))
            or not 0 <= value <= 2**53 or not isfinite(value)):
        raise ValueError("Expected a non-negative measurement")
    return value


def reader_order(reader, wire, streams, limit):
    counts, points = validate(reader, wire, streams, limit)
    state, gaps = classify(points)
    first = gaps[0] if gaps else {}
    return dict(
        points=len(points), limit=limit,
        first_pause_ms=counts["reader_first_pause_ms"],
        first_gap_ms=counts["reader_first_gap_ms"],
        gap_position=state["first_observation"], prior_pauses=first.get("prior_stops"),
        since_resume_ms=first.get("after_resume_ms"),
        pauses=counts["reader_stops"], pause_ms=counts["reader_stopped_ms"],
        gap_observations=len(gaps), observed_missing=state["missing"],
        pending_pause=state["pending"])


def server_history(media, tcp, attribution):
    """Use recorded window ends, retaining unknown, zero and censored samples."""
    last = first = seen = previous = None
    requests = misses = 0
    unknown = 0
    for index, row in enumerate(media, 1):
        stamp = number(row["time_ms"])
        if last is not None and stamp <= last:
            raise ValueError("Server time did not advance")
        count, missed = row.get("nack_requests"), row.get("history_misses")
        if count is None or missed is None:
            unknown += 1
        else:
            requests += number(count)
            misses += number(missed)
            if missed > count:
                raise ValueError("More history misses than requests")
            if count and first is None:
                first, previous, seen = index, last, stamp
        last = stamp
    # An incomplete media trace can show a request but cannot establish its onset.
    summary = dict(windows=len(media), unknown_windows=unknown,
                   requests_observed=requests if len(media) > unknown else None,
                   misses_observed=misses if len(media) > unknown else None,
                   first_positive_window=first, tcp_attribution=attribution,
                   limit_readings=None, limit_max_ms=None,
                   limit_sample_ms=None, feedback_end_ms=None,
                   previous_end_ms=None, reported_order="unattributed")
    if attribution != "consistent":
        return summary
    if not tcp:
        raise ValueError("Missing TCP evidence")
    flow = start = last = hit = value = None
    readings = 0
    for row in tcp:
        stamp = number(row["ms"])
        if flow is None:
            flow, start = number(row["flow"]), stamp
        if (number(row["flow"]) != flow or not flow or (last is not None and stamp <= last)):
            raise ValueError("Ambiguous flow or unordered TCP sample")
        last = stamp
        if row.get("rwnd_limited") is None:
            continue
        limited = number(row["rwnd_limited"], integer=False)
        if value is not None and limited < value:
            raise ValueError("Decreasing TCP counter")
        value = limited
        readings += 1
        if hit is None and limited > 0:
            hit = stamp

    def relative(t):
        return t-start if t is not None else None

    if unknown or not media:
        order = "incomplete_windows"
    elif hit is None:
        order = "no_positive_limit_sample"
    elif seen is None:
        order = "no_feedback"
    elif previous is not None and hit <= previous:
        order = "by_previous_window"
    elif hit <= seen:
        order = "by_positive_window"
    else:
        order = "later_sample"
    summary.update(limit_readings=readings, limit_max_ms=value,
                   limit_sample_ms=relative(hit), feedback_end_ms=relative(seen),
                   previous_end_ms=relative(previous), reported_order=order)
    return summary


def sample(attempt, run, label):
    """Only allow the pinned arm/watermark combinations, including failed wakes."""
    arm, mode = run["arm"], run["mode"]
    slot = run["slot"]
    if (run.get("status") not in {"ok", "marker_review", "late", "no_sound_observed"}
            or run.get("wake_status") not in {"on_time", "late", "no_sound_observed"}
            or run.get("reader_verified") not in ("0", "1")
            or run.get("tcp_reason") not in {"consistent", "missing_ack", "byte_mismatch"}
            or label not in ("H", "Q") or not re.fullmatch(label + r"[0-9]{2}", slot)
            or arm not in ("A", "B") or mode not in ("calibrated", "calibrated_rate")
            or attempt["mode"] != mode or attempt["variant"] != "b4slice"
            or run["run"] != attempt["key"] + "-" + mode
            or attempt["parallel"] is not False):
        raise ValueError("Unknown or mixed attempt")
    if label == "H":
        if "pressure" in attempt:
            raise ValueError("Mixed reader configuration")
        if type(attempt["marker_flag"]) is not int or attempt["marker_flag"] != int(arm == "B"):
            raise ValueError("Mismatched observer")
        readers = attempt["marker_reader"]
        limit = 65536
    else:
        if "marker_reader" in attempt or "marker_flag" in attempt:
            raise ValueError("Unexpected markers")
        readers = attempt["pressure"]
        limit = 65536 if arm == "A" else 524288
    if not (len(readers) == len(attempt["wires"]) == len(attempt["streams"]) == 1):
        raise ValueError("Not a single flow")
    a = reader_order(readers[0], attempt["wires"][0], attempt["streams"][0], limit)
    b = server_history(attempt["stats"]["media"], attempt.get("attributed_tcp"),
                       run["tcp_reason"])
    return dict(slot=slot, arm=arm, mode=mode, status=run["status"],
                wake_status=run["wake_status"], original_reader=run["reader_verified"],
                **a, **b)


def audit(attempts, runs, label):
    result = []
    seen = set()
    for attempt, run in zip(attempts, runs, strict=True):
        if run["run"] in seen or run["slot"] != f"{label}{len(result):02d}":
            raise ValueError("Duplicate attempt or incomplete order")
        seen.add(run["run"])
        result.append(sample(attempt, run, label))
    if len(result) != {"Q": 25, "H": 26}.get(label):
        raise ValueError("Incomplete study")
    return result


def export(source, root, label, destination):
    attempts = [json.loads(line) for line in (source/"ab.jsonl").read_bytes().splitlines()]
    with (root/"avatar-engine-rtc-runs.csv").open(encoding="utf-8-sig", newline="") as f:
        runs = list(csv.DictReader(f))
    result = audit(attempts, runs, label)
    with destination.open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, list(result[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(result)
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("label", choices=("H", "Q"))
    cli.add_argument("source", type=Path)
    cli.add_argument("root", type=Path)
    cli.add_argument("destination", type=Path)
    args = cli.parse_args()
    data = export(args.source, args.root, args.label, args.destination)
    print(dict(Counter(row["reported_order"] for row in data)))
