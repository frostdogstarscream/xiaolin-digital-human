"""Check the diagnostic label on a local WebRTC test pattern, without a gateway."""
import json
from pathlib import Path

from playwright.sync_api import sync_playwright


def rehearse(page, protected):
    return page.evaluate("""async coalesce=>{
      const a=new RTCPeerConnection({iceServers:[],bundlePolicy:'max-bundle'});
      const b=new RTCPeerConnection({iceServers:[],bundlePolicy:'max-bundle'});
      const video=document.createElement('video'), label=document.createElement('span');
      document.body.append(video,label);
      video.autoplay=video.muted=video.playsInline=true;
      const canvas=document.createElement('canvas');
      canvas.width=320;canvas.height=180;
      const ctx=canvas.getContext('2d');
      const [track]=canvas.captureStream(0).getVideoTracks();
      const stream=new MediaStream();
      b.ontrack=e=>stream.addTrack(e.track);
      a.addTrack(track);
      const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
      async function wait(ok,ms){
        const end=performance.now()+ms;
        while(!ok()){
          if(performance.now()>=end)throw Error('display check timeout');
          await delay(20);
        }
      }
      async function local(peer,desc){
        await peer.setLocalDescription(desc);
        await wait(()=>peer.iceGatheringState==='complete',5000);
        return peer.localDescription;
      }
      // In the second arm withhold every fifth JS callback, not a media frame.
      // Independently read the cumulative callback and submission numbers at
      // getStats completion. These counters never cross the validation socket.
      let submitted=null,seen=0,total=0,requests=0,reads=0,stop,drawn=0,playing=true;
      const rows=[];
      const rvfc=video.requestVideoFrameCallback.bind(video);
      video.requestVideoFrameCallback=fn=>{
        requests++;
        function dispatch(now,meta){
          total++;
          if(coalesce&&total%5===0){rvfc(dispatch);return;}
          submitted=meta.presentedFrames;
          seen++;
          fn(now,meta);
        }
        return rvfc(dispatch);
      };
      const stats=b.getStats.bind(b);
      let before,after;
      b.getStats=async()=>{
        const r=await stats();
        before=after;
        after={at:performance.now(),submitted,seen};
        reads++;
        return r;
      };
      const demo={pc:b,ws:{readyState:1,bufferedAmount:0,send(text){
        const r=JSON.parse(text).metrics;
        const match=label.textContent.match(/提交 ([0-9.]+) fps · 回调 ([0-9.]+) fps/);
        const leak=['submitted','callbacks','display_ms','display_fps'].some(k=>k in r);
        if(!before||before.submitted==null||after.submitted==null||!match){
          rows.push({absent:true,leak,unanchored:before?.submitted==null,
            blank:label.textContent.includes('提交 — fps · 回调 — fps')});
          return;
        }
        const dt=after.at-before.at,s=after.submitted-before.submitted,c=after.seen-before.seen;
        rows.push({s,c,ms:Math.round(dt),skipped:r.callback_skips,leak,
          submitted:Number(match[1]),callbacks:Number(match[2]),
          maxError:Math.round(Math.max(Math.abs(s*1000/dt-Number(match[1])),
            Math.abs(c*1000/dt-Number(match[2])))*1000)/1000});
      }}};
      const draw=setInterval(()=>{
        if(!playing)return;
        ctx.fillStyle=++drawn%2?'#5a1':'#c55';
        ctx.fillRect(0,0,320,180);
        track.requestFrame();
      },20);
      try{
        await b.setRemoteDescription(await local(a,await a.createOffer()));
        await a.setRemoteDescription(await local(b,await b.createAnswer()));
        await wait(()=>b.connectionState==='connected'&&stream.getVideoTracks().length,8000);
        video.srcObject=stream;
        await video.play();
        stop=AvatarPerformance.watch(demo,video,label);
        await wait(()=>rows.length>=3,6000);
        playing=false;
        await wait(()=>rows.some(r=>r.c===0&&r.s===0),3400);
        playing=true;
        const count=rows.length;
        await wait(()=>rows.length>=count+2,4000);
        stop();stop=null;
        return {coalesce,rows,total,seen,reads,requests,cleared:label.textContent===''};
      }finally{
        stop?.();clearInterval(draw);track.stop();
        a.close();b.close();video.srcObject=null;video.remove();label.remove();
      }
    }""",protected)


def verify(data):
    rows = data["rows"]
    if (not data["cleared"] or data["requests"] != data["seen"]+1
            or data["reads"] != len(rows)+1 or len(rows)<6):
        raise AssertionError("Extra callback, poll, missing feedback or stale label")
    # watch() registers the callback at the first poll. Only the initial
    # interval may lack a baseline, and then the display must remain unknown.
    if rows[0].get("absent"):
        if rows[0]["leak"] or not rows[0]["unanchored"] or not rows[0]["blank"]:
            raise AssertionError("Unjustified missing display baseline")
        rows = rows[1:]
    if any(r["leak"] or r.get("absent") or r["s"]-r["c"]!=r["skipped"] or r["maxError"]>.2
           for r in rows):
        raise AssertionError("Diagnostic rates do not match the independent observation")
    if not any(r["s"]==r["c"]==0 for r in rows) or not rows[-1]["c"]:
        raise AssertionError("Missing stall or resumption")
    if data["total"]-data["seen"] != (data["total"]//5 if data["coalesce"] else 0):
        raise AssertionError("Callback suppression did not match the selected arm")


def main():
    with sync_playwright() as service:
        browser = service.chromium.launch(channel="msedge", headless=True,
            args=["--disable-background-networking", "--autoplay-policy=no-user-gesture-required","--mute-audio"])
        try:
            print(browser.version, flush=True)
            for arm in "ABBA":
                page = browser.new_page()
                try:
                    page.route("**/*", lambda route: route.abort())
                    for filename in ("rtc_transport.js", "performance_monitor.js"):
                        page.add_script_tag(path=str(Path(__file__).with_name(filename)))
                    row = rehearse(page, arm == "B")
                    print(json.dumps(row, separators=(",", ":")), flush=True)
                    verify(row)
                finally:
                    page.close()
        finally:
            browser.close()


if __name__ == "__main__":
    main()
