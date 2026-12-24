"""Join repeat-NACK pressure with the preceding feedback. No packet identities."""
import argparse
import csv
import gzip
import json
from pathlib import Path

from compare_rtc_trials import read


FIELDS = ("window_ms", "route_id", "rtt_ms", "nack_rtt_guard_ms", "nack_requests",
          "history_misses", "repair_guard", "repair_first", "repair_repeats", "repair_candidates",
          "repair_payload", "nack_rtt_skips", "nack_coalesced", "nack_pressure_skips",
          "nack_age_128_511", "nack_age_512_1023", "video_lost", "audio_lost", "freezeCount",
          "freeze_ms", "send_gap_ms", "receive_gap_ms")


def join(runs, windows):
    # A receive-side RTT at the end of the window was not known during it.
    # Neither reading proves the sub-second pressure/feedback conditions held.
    refs = {r["run"]: r for r in runs}
    if len(refs) != len(runs):
        raise ValueError("Duplicate trial")
    last = {}
    for w in windows:
        key = w["run"]
        r = refs[key]
        prior = last.get(key, {})
        counts = ("nack_requests", "history_misses", "repair_first", "repair_repeats",
                  "repair_candidates", "repair_guard", "nack_coalesced")
        if (w.get("repair_meter") != 1 or w["window"] != prior.get("window", 0) + 1
                or any(type(w.get(k)) is not int or w[k] < 0 for k in counts)
                or w["repair_guard"] != int(r["config"] == "b4rtt")
                or r["config"] not in ("b4observe", "b4rtt")
                or w["nack_requests"] != w["history_misses"] + w["repair_first"] + w["repair_repeats"]
                or w["repair_candidates"] > w["repair_repeats"]
                or w["nack_coalesced"] > w["repair_repeats"]
                or (w.get("nack_rtt_skips") or 0) != w["repair_guard"] * w["repair_candidates"]
                or (w.get("nack_rtt_skips") or 0) > w["nack_coalesced"]):
            raise ValueError("Inconsistent repeat counters")
        yield dict(slot=r["slot"], group=r["block"], arm=r["arm"], mode=r["mode"],
                   window=w["window"], prior_rtt_ms=prior.get("rtt_ms"),
                   **{k: w.get(k) for k in FIELDS})
        last[key] = w
    for key, r in refs.items():
        if int(r["windows"]) != last.get(key, {}).get("window", 0):
            raise ValueError("Incomplete repeat coverage")


def export(directory):
    with gzip.open(directory / "media.jsonl.gz", "rt", encoding="utf8") as media:
        rows = list(join(read(directory, "runs"), map(json.loads, media)))
    if not rows:
        raise ValueError("No windows")
    with (directory / "repair-windows.csv").open("x", encoding="utf8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    print(len(export(parser.parse_args().directory)))
