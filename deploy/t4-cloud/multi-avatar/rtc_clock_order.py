"""Classify rejected audio clock records without repairing or re-pairing a trace."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

import rtc_media_clock as paired
from rtc_clock_intervals import read_locked, save


def inspect_audio(audio, phase, upper):
    """Check each sample on its original lattice. Never sort or manufacture times."""
    if not isinstance(audio, list) or not 1 <= len(audio) <= paired.LIMIT:
        raise ValueError("empty")
    if not paired.whole(upper, paired.LIMIT):
        raise ValueError("range")
    # A singleton uses all original stamp/level/time checks except adjacency.
    points = [paired.clean_audio([q], phase)[0] for q in audio]
    if any(q[1] >= upper + 100 for q in points):
        raise ValueError("audio range")
    defects = []
    for i, (a, b) in enumerate(zip(points, points[1:]), 1):
        t, n, _, read = a
        u, m, _, seen = b
        flags = [label for label, bad in (
            ("unit_repeat", m == n), ("unit_reverse", m < n),
            ("source_tie", u == t), ("source_reverse", u < t),
            ("read_reverse", seen < read)) if bad]
        if flags:
            defects.append(dict(right_index=i, reason="+".join(flags), units=m - n,
                                source_step_ms=round(u - t, 3), read_step_ms=round(seen - read, 3),
                                prior_ms=round(t - points[i-2][0], 3) if i > 1 else None,
                                next_ms=round(points[i+1][0] - u, 3) if i + 1 < len(points) else None))
    return defects


def audit(source, plan, *, partial=False):
    plans, records = read_locked(source, plan, partial)
    checked = paired.audit_clocks(source, plans)["runs"]
    summary, details = [], []
    for p, w, row in zip(plans, records, checked, strict=True):
        if p["arm"] != "B":
            continue
        if row["run"] != w["key"] + "-" + p["mode"]:
            raise ValueError("run")
        info = dict(slot=p["slot"], mode=p["mode"], probe=int(int(p["slot"][1:]) < 2))
        result = row["clock_result"]
        rejected = row.get("clock_issue") == "audio_order"
        if result in ("absent", "invalid") and not rejected:
            summary.append(dict(**info, original=result))
            continue
        blob = (source / (row["run"] + ".clock.json")).read_bytes()
        if sha256(blob).hexdigest() != w.get("clock_file"):
            raise ValueError("clock digest")
        windows = w["stats"]["media"]
        audio = json.loads(blob)["audio"]
        failures = inspect_audio(audio, paired.origins(windows), windows[-1]["clock_audio_units"])
        if bool(failures) != rejected:
            raise ValueError("inconsistent order finding")
        summary.append(dict(**info, original=result, samples=len(audio), defects=len(failures)))
        details.extend(dict(**info, **item) for item in failures)
    return summary, details


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "plan", "dest"):
        cli.add_argument(key, type=Path)
    args = cli.parse_args()
    summary, details = audit(args.source, args.plan)
    args.dest.mkdir(parents=True, exist_ok=False)
    save(args.dest / "summary.csv", summary)
    save(args.dest / "anomalies.csv", details)
