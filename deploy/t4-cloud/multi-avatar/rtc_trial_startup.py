"""Per-run early queue evidence. Input is the anonymized export, never raw packets."""
import argparse
from collections import defaultdict
import csv
import gzip
import json
from pathlib import Path


def tcp_start(samples):
    # Anchor at the first bulk sample and take two consecutive ~400 ms deltas.
    # ss is sampled asynchronously, so this is not the first exact second.
    for i, begin in enumerate(samples):
        if (begin.get("bytes_sent") or 0) < 32768:
            continue
        if i+2 >= len(samples):
            break
        mid, end = samples[i+1:i+3]
        if not all(300 <= b["ms"]-a["ms"] <= 550 for a,b in ((begin,mid),(mid,end))):
            break
        if not begin["bytes_sent"] <= (mid.get("bytes_sent") or 0) <= (end.get("bytes_sent") or 0):
            break
        elapsed = end["ms"]-begin["ms"]
        count = int(end["bytes_sent"]-begin["bytes_sent"])
        return dict(tcp_ms=elapsed,tcp_bytes=count,tcp_mbps=round(count*.008/elapsed,3))
    return dict(tcp_ms=None,tcp_bytes=None,tcp_mbps=None)


def measure(run, media, tcp, turns):
    def top(items, key):
        return max((w[key] for w in items if w.get(key) is not None),default=None)
    def total(items, key):
        values = [w[key] for w in items if w.get(key) is not None]
        return sum(values) if values else None
    start, later = media[:6], media[6:]
    first = next((w for w in turns if int(w["turn"])==1),{})
    frames = top(media,"initial_video_frames")
    fields = tcp_start(tcp if run.get("tcp_reason")=="consistent" else [])
    return dict(run=run["run"],slot=run["slot"],arm=run["arm"],block=run["block"],
                mode=run["mode"],status=run["status"],**fields,
                startup_frames=frames,startup_rtp_bytes=top(media,"initial_video_bytes") if frames==50 else None,
                feedback_frames=top(media,"relay_start_frames"),exit_reason=top(media,"relay_start_exit"),
                early_windows=len(start),early_audio_buffer_peak=top(start,"audio_buffer_ms"),
                early_video_buffer_peak=top(start,"video_buffer_ms"),early_rtt_peak=top(start,"rtt_ms"),
                early_freeze_ms=total(start,"freeze_ms"),later_freeze_ms=total(later,"freeze_ms"),
                first_ms=first.get("firstMs"),browser_ms=first.get("browserMs"))


def export(root, target):
    def table(name):
        with (root/("avatar-engine-rtc-"+name+".csv")).open(encoding="utf8",newline="") as f:
            return list(csv.DictReader(f))
    grouped = defaultdict(list)
    with gzip.open(root/"media.jsonl.gz","rt",encoding="utf8") as src:
        for line in src:
            sample = json.loads(line)
            grouped[sample["run"]].append(sample)
    tcp, turns = defaultdict(list), defaultdict(list)
    for s in table("tcp"):
        tcp[s["run"]].append(dict(ms=int(s["ms"]),bytes_sent=float(s["bytes_sent"]) if s.get("bytes_sent") else None))
    for s in table("turns"):
        turns[s["run"]].append(s)
    rows = [measure(r, grouped[r["run"]], tcp[r["run"]], turns[r["run"]]) for r in table("runs")]
    with target.open("x",encoding="utf8",newline="") as dest:
        writer = csv.DictWriter(dest,fieldnames=list(rows[0]),lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return rows


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("output",type=Path)
    args=parser.parse_args()
    export(args.folder,args.output)
