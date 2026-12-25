"""Measure inter-peer frame gaps separately from same-peer playback intervals.

Reads the already anonymized browser event, run and frame tables. All clocks
here are page-relative milliseconds. No server timestamp is mixed in.
"""
import argparse
import csv
import gzip
import json
import re
from collections import defaultdict
from itertools import groupby
from pathlib import Path


class EvidenceError(ValueError):
    """Incomplete timeline. Never impute a zero-length handoff."""


def need(ok, reason):
    if not ok:
        raise EvidenceError(reason)


def number(value, reason="time"):
    if type(value) is str and re.fullmatch(r"[0-9]{1,10}", value):
        value = int(value)
    need(type(value) is int and 0 <= value < 2**32, reason)
    return value


def flag(value):
    if type(value) is bool:
        return value
    need(value in ("True", "False"), "flag")
    return value == "True"


def sessions(events):
    players = []
    last_ms = 0
    previous_close = 0
    descriptions = []
    for i, event in enumerate(events, 1):
        need(number(event.get("attempt"), "attempt") == i, "attempt")
        at = number(event.get("ms"))
        need(at >= last_ms, "event_order")
        last_ms = at
        if flag(event.get("probe")):
            need(event.get("frameMs") in (None, ""), "probe_frame")
            continue
        need(previous_close is not None and at >= previous_close, "peer_overlap")
        end = event.get("closedMs")
        previous_close = None if end in (None, "") else number(end)
        if previous_close is not None:
            need(at <= previous_close, "close_order")
        route = event.get("selected")
        if not route:
            need(previous_close is not None and event.get("frameMs") in (None, "")
                 and event.get("readyMs") in (None, ""), "partial_peer")
            if players:
                descriptions.append(at)
            continue
        if event.get("injected") not in (None, ""):
            need(not flag(event["injected"]), "injected_frame")
        tier = number(event.get("tier"), "route")
        need(route == {1: "prflx", 2: "udp", 3: "tcp"}.get(tier), "route")
        ready, callback = number(event.get("readyMs")), number(event.get("frameMs"))
        need(at <= ready <= callback and (previous_close is None or callback <= previous_close),
             "connection_order")
        if players:
            descriptions.append(at)
        players.append((at, ready, callback, previous_close))
    need(len(players) in (1, 2) and players[-1][-1] is None, "peer_count")
    return players, descriptions


def intervals(frames, expected):
    first = []
    prev = prev_time = last_old = None
    peak = count = long = 0
    for row in frames:
        n = number(row.get("frame"), "frame")
        at = number(row.get("presentation_ms"), "presentation")
        need(n > 0 and (prev_time is None or at >= prev_time), "frame_order")
        if prev is None or n <= prev:
            need(n == 1 and len(first) < 2 and prev != n, "counter_reset")
            first.append(at)
            last_old = prev_time
        else:
            delta = at - prev_time
            peak = max(peak, delta)
            long += int(delta >= 120)
        prev, prev_time = n, at
        count += 1
    need(count > 0 and count == expected, "coverage")
    return first, last_old, peak, long


def measure(run, events, frames):
    """Require a frame counter reset and a new connected media peer together."""
    data = dict(evidence="missing", players=None, same_peak_ms=None, same_ge120=None,
                old_last_ms=None, closed_ms=None, first_description_ms=None,
                final_description_ms=None, ready_ms=None, first_present_ms=None,
                callback_ms=None, before_close_ms=None, next_description_ms=None,
                retry_ms=None, connect_ms=None, to_frame_ms=None, callback_offset_ms=None,
                gap_ms=None, close_to_callback_ms=None)
    try:
        need(number(run.get("overflow"), "overflow") == 0, "overflow")
        players, descriptions = sessions(events)
        starts, old, peak, long = intervals(frames, number(run.get("frames"), "coverage"))
        need(len(starts) == len(players), "alignment")
        for stamp, (desc, ready, callback, end) in zip(starts, players):
            need(ready <= stamp <= callback, "first_frame_order")
        data.update(players=len(players), same_peak_ms=peak, same_ge120=long)
        if len(players) == 1:
            return dict(data, evidence="steady")
        closed = players[0][-1]
        new = starts[-1]
        desc, ready, callback, _ = players[1]
        need(old <= closed <= descriptions[0] <= desc <= ready <= new, "transition_order")
        return dict(data, evidence="handoff", old_last_ms=old, closed_ms=closed,
                    first_description_ms=descriptions[0], final_description_ms=desc,
                    ready_ms=ready, first_present_ms=new, callback_ms=callback,
                    before_close_ms=closed-old, next_description_ms=descriptions[0]-closed,
                    retry_ms=desc-descriptions[0], connect_ms=ready-desc, to_frame_ms=new-ready,
                    callback_offset_ms=callback-new, gap_ms=new-old, close_to_callback_ms=callback-closed)
    except EvidenceError as exc:
        return dict(data, evidence=str(exc))


def read(root, name):
    with (root / f"avatar-engine-rtc-{name}.csv").open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def analyze(root):
    runs = read(root, "runs")
    ids = {r["run"] for r in runs}
    slots = {r["slot"] for r in runs}
    if (not runs or len(ids) != len(runs) or len(slots) != len(runs) or "" in ids
            or any(not re.fullmatch("[A-Z][0-9]{2}", s) for s in slots)):
        raise ValueError("Expected unique recorded runs and slots")
    by_run = defaultdict(list)
    for e in read(root, "events"):
        if e["run"] not in ids:
            raise ValueError("Unbound event")
        by_run[e["run"]].append(e)
    results = []
    with gzip.open(root / "frames.jsonl.gz", "rt", encoding="utf8") as f:
        groups = groupby((json.loads(line) for line in f), key=lambda r: r["run"])
        current = next(groups, None)
        for r in runs:
            key = r["run"]
            matched = current is not None and current[0] == key
            frames = current[1] if matched else ()
            data = measure(r, by_run[key], frames)
            if matched:
                current = next(groups, None)
            results.append(dict(slot=r["slot"], status_ok=int(r["status"] == "ok"),
                                transition_ok=int(not r["recovery_issues"])
                                if "recovery_issues" in r else None, **data))
        if current is not None:
            raise ValueError("Unexpected or non-contiguous frame group")
    return results


def export(root, path):
    results = analyze(root)
    with path.open("x", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=results[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(results)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    export(args.root, args.dest)
