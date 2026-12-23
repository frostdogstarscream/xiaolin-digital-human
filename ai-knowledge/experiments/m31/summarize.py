"""Merge M3.1 pilot and confirmation evidence. Does not contact 94 or invent scores."""
import csv
import json
import hashlib
from pathlib import Path

root=Path(__file__).resolve().parents[3]/"output/knowledge-m31"


def create():
    clips=json.loads((root/"clips.json").read_bytes())
    turns=[]
    media=[]
    manifest={}
    for path in sorted(root.glob("*.jsonl")):
        records=[json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
        manifest[path.name]=hashlib.sha256(path.read_bytes()).hexdigest()
        if path.stem=="matched":
            assert len(records)==20
            with (root/"matched.csv").open("w",encoding="utf-8-sig",newline="") as stream:
                writer=csv.writer(stream)
                writer.writerow(["编号","问题","旧库ms","新库ms","路径","新库缓存","节省ms"])
                for index in range(0,len(records),2):
                    old,new=sorted(records[index:index+2],key=lambda d:d["arm"])
                    assert (old["arm"],new["arm"])==("legacy","m3") and old["num"]==new["num"]
                    n=old["num"]
                    writer.writerow([n,clips[n]["question"],old["ms"],new["ms"],new["route"],new["cache"],
                                     round(old["ms"]-new["ms"],2)])
            continue
        for i,r in enumerate(records):
            if r["event"]=="summary":
                stats=r["stats"] or {}
                video=r.get("video",{})
                media.append(dict(run=path.stem,frames=stats.get("video_frames"),
                    checked=stats.get("alignment_checks"),errors=stats.get("alignment_errors"),
                    gaps=stats.get("speech_gaps"),server_rx_fps=video.get("fps"),
                    chrome_decode=r.get("decoded"),
                    chrome_present=None if path.stem in ("pilot","udp") else r.get("presented"),
                    freezes=r.get("freezes"),freeze_s=r.get("freezeSeconds"),
                    lost=r.get("lost"),received=r.get("received"),audio_lost=r.get("audioLost"),
                    p99=video.get("p99",r.get("p99")),max_gap=video.get("max",r.get("max")),
                    over80=video.get("over80",r.get("over80")),av_p95=r.get("avP95")))
            if r["event"] not in ("turn","fail"):continue
            n=r.get("num")
            timing=r.get("timing") or {}
            label=""
            if r["event"]=="fail":label="失败"
            elif path.stem in ("pilot","udp"):label="探索轮"
            elif r.get("contaminated") or not r.get("hear") or r["hear"]<0 or r["asrMs"]<0:label="残音或提前截断"
            elif r["asr"].strip("！？。，.?! ")!=clips[n]["question"]:label="转写有差异"
            turns.append(dict(run=path.stem,line=i+1,id=n,arm=r.get("arm"),
                query=clips[n]["question"] if n is not None else r.get("spec"),asr=r.get("asr"),
                answer=r.get("answer"),note=label,route=timing.get("route"),
                cache=timing.get("cache"),audio_cache=timing.get("audio_cache"),
                asr_ms=r.get("asrMs"),kb_ms=timing.get("kb_ms"),generation_stage_ms=timing.get("llm_ms"),
                first_enqueue_ms=timing.get("first_enqueue_ms"),tts_total_ms=timing.get("tts_ms"),
                playback_ms=r.get("play"),receiver_ms=r.get("hear"),
                interrupt_ms=r.get("ack"),last_old_audio_ms=r.get("residue"),
                follow=r.get("follow"),followAnswer=r.get("followAnswer"),followHeard=r.get("followHeard")))
    for name,rows in (("turns",turns),("media",media)):
        if rows:
            with (root/(name+".csv")).open("w",encoding="utf-8-sig",newline="") as stream:
                writer=csv.DictWriter(stream,fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
    (root/"evidence.json").write_text(json.dumps(manifest,indent=2),encoding="utf8")
    print(len(turns),"trial records,",len(media),"media reports")


if __name__=="__main__":
    create()
