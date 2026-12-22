"""Summarize a release's server-side slow trace, without exporting content or identifiers."""
import argparse
import collections
import json
import statistics
from pathlib import Path


def summary(folder):
    current = folder / "slow-requests.jsonl"
    turns = {}
    malformed = 0
    play = folder / "playback.jsonl"
    played = collections.defaultdict(list)
    render = {}
    browser = folder / "browser.jsonl"
    heard = {}
    for path in (current.with_suffix(".jsonl.1"), current, play.with_suffix(".jsonl.1"), play,
                 browser.with_suffix(".jsonl.1"), browser):
        if not path.is_file():
            continue
        with path.open(encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                    if row.get("validation") is not False:
                        continue
                    key = row["turn_id"]
                    if row["phase"] == "browser":
                        if key and row.get("source") == "voice" and type(row.get("tail_to_reply_ms")) is int:
                            heard[key] = row
                        continue
                    if row["phase"] == "playing":
                        if row.get("source")=="voice" and isinstance(row.get("pcm_to_play_ms"), (float,int)):
                            played[row["model"]].append(row)
                            render[key]=row
                        continue
                    if not isinstance(row.get("elapsed_ms"),(float,int)):
                        raise ValueError("Missing elapsed time")
                    if not key or (row["phase"] == "waiting" and key in turns):
                        continue
                    turns[key] = row
                except (KeyError, ValueError, TypeError, AttributeError):
                    malformed += 1
    result = dict(slow_requests=len(turns), phases=collections.Counter(r["phase"] for r in turns.values()),
                  malformed=malformed, longest=[])
    groups = collections.defaultdict(list)
    for r in heard.values():
        name = '/'.join([r.get('model','unknown'),str(r.get('vad_ms')), 'tool' if r.get('tool_used') else 'ordinary'])
        groups[name].append(r["tail_to_reply_ms"])
    result["browser_reply"] = {
        name: dict(samples=len(values), median_ms=statistics.median(values),
                   p95_ms=sorted(values)[(95*len(values)-1)//100],
                   under_1s=sum(v < 1000 for v in values), over_1s=sum(v > 1000 for v in values))
        for name,values in groups.items()}
    fields = ("tool_args_at_ms", "tool_result_at_ms", "resume_at_ms", "resumed_created_at_ms",
              "knowledge_ms", "memory_ms", "web_ms", "attendance_ms", "mcp_ms", "direct_mcp_ms",
              *(k+'_'+part for k in ('knowledge','memory') for part in ('rows','sql_ms','embed_ms','rank_ms','rerank_ms')),
              "started_utc", "model", "source", "phase", "elapsed_ms", "tool_used",
              "stop_queue_ms", "created_arrival_ms", "created_queue_ms", "pcm_arrival_ms",
              "pcm_queue_ms", "notify_ms", "nod_ms", "loop_lag_ms", "longest_stage")
    result["by_model_stage"] = collections.Counter(
        (r.get("model","unknown") + "/" + r.get("longest_stage", "unresolved"))
        for r in turns.values())
    stages = ("pcm_pack_ms","input_wait_ms","lookahead_ms","infer_batch_ms","compose_push_ms","rtc_queue_ms")
    result["voice_playback"] = {}
    for model, group in played.items():
        waits = sorted(r["pcm_to_play_ms"] for r in group)
        slow = [r for r in group if r["pcm_to_play_ms"]>1000]
        result["voice_playback"][model] = dict(
            samples=len(group),median_ms=round(statistics.median(waits),2),
            p95_ms=waits[(95*len(waits)-1)//100],max_ms=waits[-1],over_1s=len(slow),
            stop_to_play_over_2s=sum(r.get("stop_to_play_ms",0)>2000 for r in group),
            longest_render_stage_over_1s=collections.Counter(
                max(stages,key=r.get) if all(k in r for k in stages) else "unresolved"
                for r in slow))
    for row in sorted(turns.values(), key=lambda r:r["elapsed_ms"], reverse=True)[:10]:
        details = {k:row[k] for k in fields if k in row}
        timing = render.get(row["turn_id"],{})
        details.update({k:timing[k] for k in ("stop_to_play_ms","pcm_to_play_ms",*stages) if k in timing})
        client = heard.get(row["turn_id"],{})
        details.update({k:client[k] for k in ("tail_to_stop_ms","tail_to_reply_ms","play_notice_to_sound_ms") if k in client})
        result["longest"].append(details)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="The release state/timing directory")
    args = parser.parse_args()
    if not args.folder.is_dir():
        parser.error("No timing directory. Check the release and whether a request has been recorded.")
    print(json.dumps(summary(args.folder), ensure_ascii=False, indent=2))
