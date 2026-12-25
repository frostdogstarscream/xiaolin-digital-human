"""Validate a Playwright-only audio meter and export bounded integer windows.

State describes the observed interval. RTP counters do not identify an exact
syllable, and a quiet interval can include low-level sound. Do not use this
data to assert that a particular word reached a listener.
"""
from collections import Counter
import csv

STATES = ("unknown", "quiet", "reply", "boundary", "other")
COLUMNS = ("elapsed_ms", "wall_ms", "state", "playing", "transitions", "pulses",
           "rms_ppm", "received", "lost_change", "concealed", "silent_concealed",
           "removed", "inserted", "duration_ms")
COUNTERS = ("version", "reads", "errors", "resets", "stale", "drops", "starts",
            "ends", "interrupts", "truncated")
SUMS = ("elapsed_ms", "received", "concealed", "silent_concealed", "removed", "inserted")


def integer(x, low=0, high=2**53 - 1):
    return type(x) is int and low <= x <= high


def validate_item(item):
    if not isinstance(item, list) or len(item) != len(COLUMNS):
        raise ValueError("Unknown audio window layout")
    row = dict(zip(COLUMNS, item))
    for i, (name, value) in enumerate(row.items()):
        if i >= 6 and value is None:
            continue
        if not integer(value, -(2**53 - 1) if name == "lost_change" else 0):
            raise ValueError("Invalid counter: " + name)
    elapsed, wall, state, playing, transitions, pulses, rms = item[:7]
    if (not 350 <= elapsed or state >= len(STATES) or playing > 1 or
            (rms is not None and rms > 1_000_000)):
        raise ValueError("Invalid duration or state")
    if state:
        if (None in item or not 0 < wall or elapsed > 2600 or abs(elapsed - wall) > 151
                or row["silent_concealed"] > row["concealed"] or not row["received"]):
            raise ValueError("Classified incomplete interval")
        # The JS observer classifies before rounding. At 3162 ppm retain its
        # decision, since the unrounded threshold is 3162.27766... ppm.
        if (bool(transitions) != (state == 3)
                or state == 1 and (playing or pulses or rms > 3162)
                or state == 2 and (not playing or pulses < 2 or rms < 3162)
                or state == 4 and ((not playing and not pulses and rms < 3162)
                                   or (playing and pulses >= 2 and rms > 3162))):
            raise ValueError("Inconsistent audio phase")
    row["state"] = STATES[state]
    return row


def decode(record):
    if (not isinstance(record, dict) or set(record) != set(COUNTERS) | {"rows"}
            or any(not integer(record[k]) for k in COUNTERS) or record["version"] != 1
            or not isinstance(record["rows"], list)):
        raise ValueError("Unsupported audio probe")
    entries = record["rows"]
    if (len(entries) > 4096 or record["truncated"] != int(len(entries) == 4096)
            or record["reads"] < (len(entries) + 1 if entries else 0)):
        raise ValueError("Inconsistent audio counters")
    rows = [validate_item(item) for item in entries]
    if sum(row["transitions"] for row in rows) > sum(record[k] for k in ("starts", "ends", "interrupts")):
        raise ValueError("Playback markers do not cover the recorded transitions")
    return rows


def describe(record):
    if record is None:
        return dict(scope="missing"), []
    rows = decode(record)
    counts = Counter(r["state"] for r in rows)
    status = "observed"
    if any(record[name] for name in ("errors", "resets", "drops", "truncated", "stale")):
        status = "partial"
    elif (not counts["quiet"] or not counts["reply"] or not counts["boundary"]
          or not record["starts"] or not record["ends"]):
        status = "coverage"
    result = dict(scope=status, **{k: record[k] for k in COUNTERS},
                  **{state: counts[state] for state in STATES})
    return result, rows


def aggregate(rows):
    for state in STATES:
        part = [r for r in rows if r["state"] == state]
        sums = {}
        for field in SUMS:
            values = [r[field] for r in part]
            sums[field] = sum(values) if values and None not in values else None
        diffs = [r["lost_change"] for r in part]
        known = diffs and None not in diffs
        n = sums["received"]
        c, s = sums["concealed"], sums["silent_concealed"]
        yield dict(state=state, intervals=len(part), **sums,
                   positive_loss=sum(max(0, v) for v in diffs) if known else None,
                   negative_loss=sum(min(0, v) for v in diffs) if known else None,
                   non_silent=c - s if c is not None and s is not None and s <= c else None,
                   concealed_ppm=round(c * 1e6 / n) if n and c is not None else None)


def export(folder, samples):
    """Input is an ordered list of records. No peer, file or session names."""
    summaries, detail, parts = [], [], []
    for index, record in enumerate(samples, 1):
        summary, rows = describe(record)
        summaries.append(dict(index=index, **summary))
        detail.extend(dict(index=index, sample=i, **row) for i,row in enumerate(rows, 1))
        parts.extend(dict(index=index, **row) for row in aggregate(rows))
    if not summaries:
        raise ValueError("Empty series")
    for name, records in (("scope", summaries), ("windows", detail), ("states", parts)):
        fields = list(dict.fromkeys(k for row in records for k in row)) or ["index", "sample", *COLUMNS]
        with (folder / ("audio-" + name + ".csv")).open("x", encoding="utf-8", newline="") as f:
            table = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
            table.writeheader()
            table.writerows(records)
    return summaries, detail, parts
