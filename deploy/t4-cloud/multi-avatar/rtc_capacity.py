"""Optimistic FIFO calculation for one 50 Hz render, not measured WebRTC delay."""
import argparse
import csv
from pathlib import Path
from statistics import median

# Exactly 6,000,000 bits/s. One tick is the time to serve one byte.
TICKS = 750
FRAME = 20*TICKS
PERIOD = 6000*TICKS
PAUSE = 300*TICKS


def finish(start, size, phase):
    """Continuous service except in [phase + k*period, phase + k*period + pause)."""
    if phase is None:
        return start + size
    while size:
        position = (start-phase) % PERIOD
        if position < PAUSE:
            start += PAUSE-position
            position = PAUSE
        n = min(size, PERIOD-position)
        start += n
        size -= n
    return start


def envelope(sizes, pause_ms=None):
    if pause_ms is not None and (type(pause_ms) is not int or not 0 <= pause_ms < 6000):
        raise ValueError("Invalid phase")
    if not sizes or any(type(n) is not int or n <= 0 for n in sizes):
        raise ValueError("Positive frame sizes required")
    phase = None if pause_ms is None else pause_ms*TICKS
    done = worst = 0
    for i, size in enumerate(sizes):
        ready = i*FRAME
        done = finish(max(done, ready), size, phase)
        worst = max(worst, done-ready)
    return worst/TICKS, max(0, done-len(sizes)*FRAME)/TICKS


def budget(sizes):
    alone, tail = envelope(sizes)
    phases = [envelope(sizes,i) for i in range(0,6000,20)]
    worst, tails = zip(*phases)
    return dict(frames=len(sizes), payload=sum(sizes),
                kbps=round(sum(sizes)*8/(20*len(sizes)),3),
                no_pause_peak_ms=round(alone,3), no_pause_tail_ms=round(tail,3),
                phase_low_ms=round(min(worst),3), phase_median_ms=round(median(worst),3),
                phase_high_ms=round(max(worst),3), phase_tail_ms=round(max(tails),3),
                over_300ms=sum(x > 300 for x in worst), phase_count=len(worst))


def payloads(rows):
    """Strip each four-byte Annex B start code. Leave encoded NALs intact."""
    if len(rows) != 312:
        raise ValueError("Expected 156 pairs")
    result = {"A":[], "B":[]}
    for i, row in enumerate(rows):
        arm = "AB"[i%2]
        if int(row["i"]) != i//2 or row["arm"] != arm:
            raise ValueError("Unpaired input")
        nals, size = int(row["nals"]), int(row["bytes"])
        if nals <= 0 or size < nals*5:
            raise ValueError("Invalid Annex B size")
        result[arm].append(size - 4*nals)
    return result


def compare(rows):
    return {arm:budget(items) for arm,items in payloads(rows).items()}


def export(roots, target):
    records = []
    names = set()
    for root in roots:
        if root.name in names or not root.name.replace("_","").isalnum():
            raise ValueError("Invalid or duplicate profile")
        names.add(root.name)
        with (root/"paired.csv").open(encoding="utf-8-sig",newline="") as fp:
            for arm, values in compare(list(csv.DictReader(fp))).items():
                records.append(dict(profile=root.name, arm=arm, **values))
    if not records:
        raise ValueError("Expected profile folders")
    with target.open("x",encoding="utf-8",newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=list(records[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)
    return records


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    parser.add_argument("profiles",type=Path,nargs="+")
    args = parser.parse_args()
    print(len(export(args.profiles, args.output)), "measurements")
