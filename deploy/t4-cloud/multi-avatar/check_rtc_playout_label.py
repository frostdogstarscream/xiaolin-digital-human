"""Check the local playout label against archived, anonymised receiver windows.

Only deltas travel to an offline page. No media track, service or credentials
are needed. Expected values come from the independent Python interval analysis.
"""
import argparse
from collections import defaultdict
import csv
import gzip
import json
from pathlib import Path

from rtc_playout_residual import audit, counter


FIELDS = ("window", "route_id", "window_ms", "framesDecoded", "freezeCount", "freeze_ms",
          "video_buffer_ms", "audio_buffer_ms")


def fixture(root):
    details = []
    summary, _ = audit(root, details=details)
    expected = defaultdict(dict)
    elapsed = defaultdict(int)
    for item in details:
        slot, n = item["slot"], item["window"]
        segment = slot, item["anchor"]
        elapsed[segment] += item["window_ms"]
        if n - item["anchor"] >= 3 and elapsed[segment] >= 2500:
            expected[slot][str(n)] = [item["video_buffer_ms"], item["audio_buffer_ms"]]
    with (root / "avatar-engine-rtc-runs.csv").open(encoding="utf-8-sig", newline="") as f:
        slots = {r["run"]: r["slot"] for r in csv.DictReader(f)}
    windows = defaultdict(list)
    with gzip.open(root / "media.jsonl.gz", "rt", encoding="utf8") as f:
        for row in map(json.loads, f):
            data = [row.get(k) for k in FIELDS]
            if not (all(counter(n) for n in data[:6])
                    and all(n is None or counter(n) for n in data[6:])):
                raise ValueError("Cannot replay malformed browser counters")
            windows[slots[row["run"]]].append(data)
    cases = []
    for run in summary:
        slot = run["slot"]
        rows = windows[slot]
        if (not rows or any(r[0] != j or r[1] != rows[0][1] or not 500 <= r[2] <= 1800
                            for j, r in enumerate(rows, 1))):
            raise ValueError("Replay requires one contiguous, fixed route per trial")
        cases.append([rows, expected[slot]])
    return cases


def rehearse(page, data):
    return page.evaluate(r"""async cases=>{
      const saved=window.setInterval, clear=window.clearInterval;
      let tick;
      window.setInterval=(cb,ms)=>{
        if(ms!==1000)throw Error("Unexpected observer");
        tick=cb;return 17;
      };
      window.clearInterval=()=>{tick=null;};
      // Increment cumulative stats as received by snapshot / measure. A zero
      // emission count is not the same as an emitted frame with 0 ms delay.
      function report(rows){
        let ms=0,decoded=0,count=0,delay=0;
        const units={video:0,audio:0},time={video:0,audio:0};
        return index=>{
          const [n,path,delta,frames,freezes,freezeMs,v,a]=rows[Math.max(0,index-1)];
          if(index){ms+=delta;decoded+=frames;count+=freezes;delay+=freezeMs;}
          const stats=new Map([
            ['t',{type:'transport',selectedCandidatePairId:'p'}],
            ['p',{localCandidateId:'l'}],
            ['l',path===1?{candidateType:'host',protocol:'udp'}:
              {candidateType:'relay',relayProtocol:path===2?'udp':'tcp'}]]);
          for(const kind of ['audio','video']){
            const buffer=kind==='video'?v:a;
            if(index&&buffer!=null){units[kind]++;time[kind]+=buffer;}
            stats.set(kind,{id:kind,ssrc:kind==='video'?91:92,kind,type:'inbound-rtp',
              timestamp:ms,framesDecoded:decoded,freezeCount:count,totalFreezesDuration:delay/1000,
              jitterBufferEmittedCount:units[kind],jitterBufferDelay:time[kind]/1000});
          }
          return stats;
        };
      }
      let windows=0,shown=0,reads=0,unexpected=0;
      const video={srcObject:{}},label=document.createElement('span');
      document.body.appendChild(label);
      try{
        for(const [rows,expected] of cases){
          const get=report(rows);
          let cursor=0,sent=0;
          const pc={connectionState:'connected',getStats:()=>{reads++;return get(cursor++);}};
          AvatarPerformance.tracePlayout(pc);
          // Keep recovery idle checks out of the fixture. The page receives
          // metrics only. Never dispatch commands, even after a long freeze.
          const demo={pc,avatarId:'demo',userSpeaking:true,checkRoute(){},ws:{readyState:1,
            bufferedAmount:0,send:text=>{
              const r=JSON.parse(text).metrics;
              sent++;
              const actual=[sent,r.route_id,r.window_ms,r.framesDecoded,r.freezeCount,r.freeze_ms,
                            r.video_buffer_ms??null,r.audio_buffer_ms??null];
              if(JSON.stringify(actual)!==JSON.stringify(rows[sent-1])||
                 Object.keys(r).some(k=>/residual|delayed/.test(k)))unexpected++;
            }}};
          const stop=AvatarPerformance.watch(demo,video,label,()=>unexpected++);
          try{
            await tick();
            for(let i=1;i<=rows.length;i++){
              await tick();
              windows++;
              const match=label.textContent.match(/冻结后平均缓冲  视频 (\d+) ms · 音频 (\d+) ms/);
              if(match)shown++;
              if(JSON.stringify(match?[+match[1],+match[2]]:null)!==JSON.stringify(expected[i]??null))unexpected++;
            }
          }finally{stop();}
          if(sent!==rows.length||cursor!==rows.length+1||tick||label.textContent)unexpected++;
        }
      }finally{window.setInterval=saved;window.clearInterval=clear;label.remove();}
      return {trials:cases.length,windows,shown,reads,unexpected};
    }""", data)


def verify(result, data):
    windows = sum(len(rows) for rows, _ in data)
    if result != dict(trials=len(data), windows=windows, shown=sum(len(e) for _, e in data),
                      reads=windows + len(data), unexpected=0):
        raise AssertionError("Browser and offline measurements disagree")


if __name__ == "__main__":
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, nargs="+")
    args = parser.parse_args()
    scripts = Path(__file__).resolve().parents[3] / "avatar-2d/experiments/qwen-realtime-v2"
    with sync_playwright() as service:
        browser = service.chromium.launch(channel="msedge", headless=True,
                                          args=["--disable-background-networking", "--mute-audio"])
        try:
            print(browser.version, flush=True)
            for root in args.archive:
                page = browser.new_page()
                try:
                    page.route("**/*", lambda route: route.abort())
                    for name in ("rtc_transport.js", "performance_monitor.js"):
                        page.add_script_tag(path=str(scripts / name))
                    data = fixture(root)
                    result = rehearse(page, data)
                    print(json.dumps(result), flush=True)
                    verify(result, data)
                finally:
                    page.close()
        finally:
            browser.close()
