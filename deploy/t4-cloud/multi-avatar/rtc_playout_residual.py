"""Describe emitted-media delay after a browser-reported freeze.

Use only contiguous windows from the same receiver and route. Delays are
per-stream means over emitted units. They are not queue depths or lip sync.
"""
import argparse
from collections import defaultdict
import csv
import gzip
import json
from pathlib import Path
import re


LIMIT_MS = 240
HIGH_MS = 500
FIELDS = ("anchor", "route", "end", "windows", "duration_ms", "peak_video", "peak_audio",
          "both_high", "video_500", "decoded_49", "sustained")


def counter(value):
    # Rounded, nonnegative browser counters. Do not accept booleans or NaN.
    return type(value) is int and 0 <= value <= 10**10


def inspect(windows):
    """Each trigger owns only the immediately following qualifying interval."""
    segments = []
    current = None
    previous = 0
    stats = dict(windows=0, missing=0, gaps=0, measured=0, triggers=0, comparable=0,
                 marked=0, marked_ms=0, decoded_49=0, video_500=0, both_high=0)
    routes = set()

    def finish(reason):
        nonlocal current
        if current is None:
            return
        current["end"] = reason
        if reason == "below" or current["windows"]:
            stats["comparable"] += 1
        marked = current["windows"] >= 3 and current["duration_ms"] >= 2500
        current["sustained"] = int(marked)
        if marked:
            stats["marked"] += 1
            for name in ("both_high", "video_500", "decoded_49"):
                stats[name] += current[name]
            stats["marked_ms"] += current["duration_ms"]
        segments.append(current)
        current = None

    for row in windows:
        stats["windows"] += 1
        number = row.get("window")
        if not counter(number) or number <= previous:
            raise ValueError("Invalid or reused media window")
        if number != previous + 1:
            finish("gap")
            stats["gaps"] += 1
        previous = number

        route, span = row.get("route_id"), row.get("window_ms")
        if (type(route) is not int or route not in (1, 2, 3)
                or not counter(span) or not 500 <= span <= 1800
                or not counter(row.get("freezeCount")) or not counter(row.get("freeze_ms"))):
            finish("missing")
            stats["missing"] += 1
            continue
        routes.add(route)
        if current and route != current["route"]:
            finish("route")

        video, audio = row.get("video_buffer_ms"), row.get("audio_buffer_ms")
        frames = row.get("framesDecoded")
        measured = counter(video) and counter(audio) and counter(frames) and frames > 0
        stats["measured" if measured else "missing"] += 1
        if row["freezeCount"] or row["freeze_ms"]:
            finish("freeze")
            stats["triggers"] += 1
            current = dict(anchor=number, route=route, windows=0, duration_ms=0, peak_video=None,
                           peak_audio=None, both_high=0, video_500=0, decoded_49=0)
        elif not measured:
            finish("missing")
        elif video < LIMIT_MS:
            finish("below")
        elif current:
            current["windows"] += 1
            current["duration_ms"] += span
            current["peak_video"] = max(current["peak_video"] or 0, video)
            current["peak_audio"] = max(current["peak_audio"] or 0, audio)
            current["both_high"] += int(audio >= LIMIT_MS)
            current["video_500"] += int(video >= HIGH_MS)
            current["decoded_49"] += int(frames * 1000 >= 49 * span)
    finish("end")
    stats["routes"] = "/".join(map(str, sorted(routes)))
    if not stats["comparable"]:
        for name in ("marked", "marked_ms", "decoded_49", "both_high", "video_500"):
            stats[name] = None
    return stats, segments


# Exploratory display comparison. Only copy validated counters from windows
# already selected by inspect(). Do not treat an unavailable FPS as zero.
WINDOW_FIELDS = ("slot", "anchor", "route", "window", "window_ms", "video_buffer_ms",
                 "audio_buffer_ms", "framesDecoded", "presented_fps", "decoded_49", "both_49")


def selected_windows(slot, windows, segments):
    it = iter(windows)
    for segment in segments:
        if not segment["sustained"]:
            continue
        for row in it:
            if row["window"] == segment["anchor"]:
                break
        else:
            raise ValueError("Unknown segment anchor")
        for _ in range(segment["windows"]):
            row = next(it)
            fps = row.get("presented_fps")
            decoded = row["framesDecoded"] * 1000 >= 49 * row["window_ms"]
            yield dict(slot=slot, anchor=segment["anchor"], route=segment["route"],
                       window=row["window"], window_ms=row["window_ms"],
                       video_buffer_ms=row["video_buffer_ms"], audio_buffer_ms=row["audio_buffer_ms"],
                       framesDecoded=row["framesDecoded"], presented_fps=fps if counter(fps) else None,
                       decoded_49=int(decoded), both_49=int(decoded and fps >= 49) if counter(fps) else None)


def audit(root, *, details=None):
    with (root / "avatar-engine-rtc-runs.csv").open(encoding="utf-8-sig", newline="") as stream:
        runs = list(csv.DictReader(stream))
    available = defaultdict(list)
    with gzip.open(root / "media.jsonl.gz", "rt", encoding="utf8") as stream:
        for line in stream:
            row = json.loads(line)
            available[row["run"]].append(row)
    summary, events = [], []
    seen, slots = set(), set()
    for run in runs:
        key = run["run"]
        tags = {name: run[name] for name in ("slot", "mode", "arm", "status")}
        if (not key or key in seen or tags["slot"] in slots
                or not re.fullmatch("[A-Z][0-9]{2}", tags["slot"])
                or tags["arm"] not in ("A", "B")
                or not all(re.fullmatch("[a-z_]{1,40}", tags[k]) for k in ("mode", "status"))):
            raise ValueError("Invalid or duplicate trial")
        seen.add(key)
        slots.add(tags["slot"])
        windows = available.pop(key, [])
        stats, chunks = inspect(windows)
        if details is not None:
            details.extend(selected_windows(tags["slot"], windows, chunks))
        summary.append({**tags, **stats})
        events.extend({**tags, **event} for event in chunks)
    if available or not summary:
        raise ValueError("Mismatched media records")
    return summary, events


def export(root, destination):
    details = []
    summary, events = audit(root, details=details)
    destination.mkdir(parents=True, exist_ok=False)
    for name, records, fields in (("runs", summary, list(summary[0])),
                                  ("segments", events, ["slot", "mode", "arm", "status", *FIELDS]),
                                  ("windows", details, WINDOW_FIELDS)):
        with (destination / (name + ".csv")).open("x", newline="", encoding="utf8") as out:
            writer = csv.DictWriter(out, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            writer.writerows(records)
    return len(summary), len(events)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    options = parser.parse_args()
    print(export(options.archive, options.destination))
