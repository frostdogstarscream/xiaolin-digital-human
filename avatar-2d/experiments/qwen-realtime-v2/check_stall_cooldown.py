"""Bound automatic reconnects across two actual local media stalls.

For each run the tested watch() and RTCPeerConnections are real. The harness
supplies the second peer once the first reconnect is requested. No gateway,
remote TURN, mic, personal media, external resource, model or address export.
"""
import json
from pathlib import Path

from playwright.sync_api import sync_playwright


def rehearse(page, protected):
    return page.evaluate("""async guarded=>{
      const label=document.createElement('span');
      const video=document.createElement('video');
      video.autoplay=video.muted=video.playsInline=true;
      document.body.append(video);
      const audio=new AudioContext();
      await audio.resume();
      const node=audio.createOscillator(), gain=audio.createGain();
      const output=audio.createMediaStreamDestination();
      gain.gain.value=0.0;
      node.connect(gain).connect(output);
      node.start();
      const peers=[],intervals=[],tracks=[],calls=[],events=[],phases=[];
      let index=0;
      const demo={avatarId:'fictional-local',checkRoute:()=>{}};
      const stop=AvatarPerformance.watch(demo,video,label,()=>calls.push(performance.now()));
      const delay=ms=>new Promise(done=>setTimeout(done,ms));
      async function wait(ok,ms){
        const end=performance.now()+ms;
        while(!ok()){
          if(performance.now()>=end)throw Error('Timeout '+JSON.stringify({index,calls,events,phases}));
          await delay(50);
        }
      }
      async function local(pc,desc){
        await pc.setLocalDescription(desc);
        await wait(()=>pc.iceGatheringState==='complete',5000);
        return pc.localDescription;
      }
      async function phase(){
        const a=new RTCPeerConnection({iceServers:[],bundlePolicy:'max-bundle'});
        const b=new RTCPeerConnection({iceServers:[],bundlePolicy:'max-bundle'});
        peers.push(a,b);
        const canvas=document.createElement('canvas');
        canvas.width=160;canvas.height=90;
        const ctx=canvas.getContext('2d');
        const [track]=canvas.captureStream(0).getVideoTracks();
        const [sound]=output.stream.getAudioTracks();
        tracks.push(track);
        const media=new MediaStream();
        b.ontrack=e=>media.addTrack(e.track);
        a.addTrack(track);a.addTrack(sound);
        let count=0;
        const timer=setInterval(()=>{
          ctx.fillStyle=++count%2?'#c55':'#5a1';
          ctx.fillRect(0,0,160,90);
          track.requestFrame();
        },40);
        intervals.push(timer);
        await b.setRemoteDescription(await local(a,await a.createOffer()));
        await a.setRemoteDescription(await local(b,await b.createAnswer()));
        await wait(()=>b.connectionState==='connected'&&media.getTracks().length===2,8000);
        if(guarded)AvatarPerformance.protectStall(b);
        demo.pc=b;
        const state={index,rows:0,rebounds:0,retries:0,stalls:0,audio:0,stable:0,restored:0};
        let restoring=false;
        demo.ws={readyState:1,bufferedAmount:0,send(m){
          const r=JSON.parse(m).metrics;
          state.rows++;
          if(r.recover_stream){state.rebounds++;events.push([index,'rebind',r.stall_ms]);}
          if(r.reconnect_idle){state.retries++;events.push([index,'retry',r.stall_ms]);}
          if(r.framesDecoded===0){
            state.stalls++;
            if(r.audio_received>0)state.audio++;
          }else if(r.framesDecoded>3)state[restoring?'restored':'stable']++;
        }};
        phases.push(state);
        video.srcObject=media;
        const ready=video.play();
        await wait(()=>!video.paused&&video.readyState>=2,6000);
        await ready;
        await wait(()=>state.stable>=1,5000);
        clearInterval(timer);
        if(!index)await wait(()=>calls.length===1,12000);
        else{
          await wait(()=>state.stalls>=7,14000);
          restoring=true;
          const resumed=setInterval(()=>{
            ctx.fillStyle=++count%2?'#5a4':'#c54';
            ctx.fillRect(0,0,160,90);
            track.requestFrame();
          },40);
          intervals.push(resumed);
          await wait(()=>state.restored>=2,6500);
          clearInterval(resumed);
        }
        demo.pc=null;demo.ws=null;
        track.stop();a.close();b.close();
        index++;
      }
      try{
        await phase();
        await phase();
        return {guarded,calls:calls.length,interval:calls.length>1?Math.round(calls[1]-calls[0]):null,
          phases,events};
      }finally{
        stop();intervals.forEach(clearInterval);
        peers.forEach(x=>x.close());
        tracks.forEach(x=>x.stop());
        output.stream.getTracks().forEach(x=>x.stop());node.stop();
        await audio.close();video.srcObject=null;video.remove();
      }
    }""",protected)


def verify(row):
    guard = row["guarded"]
    expected = 1 if guard else 2
    if row["calls"] != expected or (not guard and not 0 < row["interval"] < 60000):
        raise AssertionError("Incorrect cross-peer cooldown")
    for i, state in enumerate(row["phases"]):
        if (state["index"] != i or not state["stable"] or state["rebounds"] != 1
                or state["retries"] != int(not i or not guard)
                or state["stalls"] < 5 or state["audio"] != state["stalls"]):
            raise AssertionError("Invalid local A/V progression")
    if (len(row["phases"]) != 2 or row["phases"][1]["stalls"] < 7
            or row["phases"][1]["restored"] < 2):
        raise AssertionError("No recovery on the replacement stream")


def main():
    with sync_playwright() as service:
        browser = service.chromium.launch(channel="msedge", headless=True,
            args=["--disable-background-networking", "--autoplay-policy=no-user-gesture-required"])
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
