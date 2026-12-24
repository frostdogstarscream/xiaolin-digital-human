"""Compare complete, matched A/B/B/A windows from the anonymous D voice CSV."""
import argparse
from collections import defaultdict
import csv
import json
import math
from pathlib import Path
from statistics import median


def summary(values):
    values = sorted(values)
    return dict(n=len(values), median=median(values), p95=values[math.ceil(.95 * len(values))-1],
                worst=max(values))


def compare(rows, *, include_short=False):
    windows = defaultdict(list)
    identities = defaultdict(set)
    environment = set()
    for row in rows:
        if not row["block"]:
            continue
        key = int(row["block"]), int(row["window"])
        if row["scenario"] != "ordinary" or not (
            row["status"] == "ok" or (include_short and row["status"] == "short-input")
        ):
            raise ValueError(f"Failed or mixed window {key}")
        if any(not row.get(k) for k in ("run", "build", "test_code", "browser", "nic", "ice", "model", "entry")):
            raise ValueError(f"Missing environment in window {key}")
        if row["parallel"] not in ("0", "1"):
            raise ValueError(f"Unknown concurrent usage in window {key}")
        if row["arm"] not in ("A", "B") or row["route_ok"] != "1":
            raise ValueError(f"Unknown arm or unverified network {key}")
        if row["size"] != "1080x1920" or row["transport"] != "udp":
            raise ValueError(f"Unexpected media settings {key}")
        identities[row["arm"]].add(row["build"])
        environment.add((row["browser"],row["nic"],row["ice"],row["test_code"],row["entry"],row["model"]))
        windows[key].append(row)
    if (not windows or len(environment) != 1 or any(len(ids) != 1 for ids in identities.values())
            or identities["A"] == identities["B"]):
        raise ValueError("Mixed builds, clients, test scripts or network conditions")
    blocks = sorted({key[0] for key in windows})
    if set(windows) != {(block, w) for block in blocks for w in range(1,5)}:
        raise ValueError("An A/B/B/A block is incomplete")
    groups = {"A": [], "B": []}
    by_block = {}
    seen = set()
    for block in blocks:
        pair = {"A": [], "B": []}
        for index, arm in enumerate("ABBA",1):
            rows = windows[block,index]
            if len(rows) != 6 or len({r["run"] for r in rows}) != 1 or rows[0]["run"] in seen:
                raise ValueError(f"Missing or reused session in block {block}")
            seen.add(rows[0]["run"])
            if len({(r["status"], r["parallel"]) for r in rows}) != 1:
                raise ValueError(f"Conflicting status within window {block}/{index}")
            for pos, (r, clip) in enumerate(zip(rows, ("year","team","listen")*2),1):
                if r["arm"] != arm or int(r["turn"]) != pos or r["clip"] != clip or int(r["first_ms"]) <= 0:
                    raise ValueError(f"Incorrect order or missing measurement in block {block}")
                pair[arm].append(int(r["first_ms"]))
            groups[arm].extend(rows)
        by_block[block] = {a:summary(values) for a,values in pair.items()}
    metrics = {}
    for field in ("first_ms","asr_ms","model_ms","render_ms","browser_ms"):
        metrics[field] = {arm:summary([int(r[field]) for r in data]) for arm,data in groups.items()}
    first = metrics["first_ms"]
    delta = {key:round(100*(first["B"][key]/first["A"][key]-1),2)
             for key in ("median","p95","worst")}
    concurrent = {arm:len({r["run"] for r in records if r["parallel"] == "1"})
                  for arm,records in groups.items()}
    short = {arm:len({r["run"] for r in records if r["status"] == "short-input"})
             for arm,records in groups.items()}
    return dict(blocks=by_block, metrics=metrics, change_percent=delta, concurrent_windows=concurrent,
                short_windows=short,
                exploratory_only=bool(any(concurrent.values()) or any(short.values()) or len(blocks)<3),
                review_latency=any(first["B"][k] > 1.05*first["A"][k] for k in ("median","p95")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("turns", type=Path)
    parser.add_argument("--model", help="Compare only the named provider")
    parser.add_argument("--candidate", help="Compare blocks containing only this candidate build")
    parser.add_argument("--include-short", action="store_true",
                        help="Keep timed windows with short transcripts for exploratory analysis")
    args = parser.parse_args()
    with args.turns.open(encoding="utf-8-sig",newline="") as data:
        rows = [r for r in csv.DictReader(data) if not args.model or args.model == r["model"]]
        if args.candidate:
            selected = {r["block"] for r in rows if r["block"] and r["arm"] == "B"
                        and r["build"] == args.candidate}
            rows = [r for r in rows if r["block"] in selected]
        print(json.dumps(compare(rows, include_short=args.include_short), indent=2))
