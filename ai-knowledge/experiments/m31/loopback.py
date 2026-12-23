"""Real media receiver on 94. No input from live sessions."""
import asyncio, json, time, sys, hashlib
from pathlib import Path
import aiohttp
import numpy as np
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription

now=time.monotonic
url="http://127.0.0.1:18771"
def log(**d):
    print(json.dumps(d,ensure_ascii=False),flush=True)
def delta(a,b):
    return round(1000*(a-b),1) if a and b else None

async def run(plan):
    clips=json.loads(Path("clips.json").read_bytes())
    async with aiohttp.ClientSession(headers={"Origin":url},timeout=aiohttp.ClientTimeout(total=30)) as http:
        async def health():
            async with http.get(url+"/api/health") as response:
                return await response.json()
        h=await health()
        assert h["release_id"]=="m31-peizong" and h["avatar_id"]=="peizong" and h["rtc_state"]=="absent",h["rtc_state"]
        pc=RTCPeerConnection(RTCConfiguration(iceServers=[]))
        tasks=[];events=[];peaks=[];video=[];audio=[]
        def get(k):
            return next((e for e in events if e["type"]==k),{})
        @pc.on("track")
        def track(t):
            async def drain():
                try:
                    while True:
                        f=await t.recv()
                        mark=now()
                        if t.kind=="video":
                            video.append((mark,f.pts))
                        else:
                            audio.append((mark,f.pts))
                            if np.max(np.abs(f.to_ndarray().astype(float)))>500:
                                peaks.append(mark)
                except Exception as e:
                    if type(e).__name__!="MediaStreamError":log(event="receiver",error=type(e).__name__)
            tasks.append(asyncio.create_task(drain()))

        async def wait(fn,timeout=12):
            stop=now()+timeout
            while not fn():
                if get("error"):raise RuntimeError(get("error").get("stage","error"))
                if now()>stop:raise TimeoutError()
                await asyncio.sleep(.01)
            return fn()
        def report(t):
            if len(t)<2:return {}
            elapsed=t[-1][0]-t[0][0]
            gaps=np.diff([f[0] for f in t])*1000
            ticks=np.diff([f[1] for f in t])
            return dict(n=len(t),fps=round((len(t)-1)/elapsed,3),p99=round(float(np.percentile(gaps,99)),2),
                max=round(float(max(gaps)),2),over80=int(sum(gaps>80)),pts_bad=int(sum(ticks!=(1800 if t is video else 960))))

        async with http.ws_connect(url+"/ws?scope=m31") as ws:
            async def pump():
                async for msg in ws:
                    d=msg.json()
                    if d["type"]!="capability_result":
                        events.append(dict(d,at=now()))
            tasks.append(asyncio.create_task(pump()))
            try:
                ready=await wait(lambda:get("ready"))
                for kind in ("audio","video"):pc.addTransceiver(kind,direction="recvonly")
                await pc.setLocalDescription(await pc.createOffer())
                async with http.post(url+"/api/offer",headers={"X-Demo-Session":ready["session_id"]},
                                     json=dict(type="offer",sdp=pc.localDescription.sdp)) as response:
                    assert response.status==200,response.status
                    await pc.setRemoteDescription(RTCSessionDescription(**await response.json()))
                await wait(lambda:len(video)>75 and len(audio)>75,25)
                video.clear();audio.clear()
                log(event="connected",codec=(await health())["video_codec"])
                async def transmit(i):
                    pcm=Path(f"q{i}.pcm").read_bytes()
                    assert hashlib.sha256(pcm).hexdigest()==clips[i]["sha256"]
                    start=now()
                    tail=None
                    for offset in range(0,len(pcm)+32000,1280):
                        await asyncio.sleep(max(0,start+(offset+1280)/32000-now()))
                        await ws.send_bytes(pcm[offset:offset+1280].ljust(1280,b"\0"))
                        if offset<len(pcm):tail=now()-(offset+1280-len(pcm))/32000
                        if get("speech_stopped"):break
                    return tail
                async def trial(spec):
                    arm="m3" if spec[0]=="B" else "legacy"
                    stop=spec[-1] if spec[-1] in ("i","v") else ""
                    i=int(spec[1:].rstrip("iv"))
                    events.clear()
                    await ws.send_json(dict(type="m31",arm=arm))
                    await wait(lambda:get("armed"),4)
                    await asyncio.sleep(.3)
                    events.clear();peaks.clear()
                    end=await transmit(i)
                    await wait(lambda:get("user_text"),4)
                    resp=await wait(lambda:get("assistant_text"),30)
                    await wait(lambda:get("playing"),30)
                    await wait(lambda:peaks,6)
                    if peaks[0]<end:raise ValueError("stale audio")
                    data=dict(event="turn",arm=arm,num=i,asr=get("user_text")["text"],answer=resp["text"],
                       asrMs=delta(get("user_text")["at"],end),play=delta(get("playing")["at"],end),
                       hear=delta(peaks[0],end),timing=get("m31_timing"))
                    if stop:
                        await asyncio.sleep(.65)
                        events.clear();peaks.clear();issued=now()
                        if stop=="i":
                            await ws.send_json(dict(type="interrupt"))
                        else:
                            follow=await transmit(1)
                        ack=await wait(lambda:get("interrupted"),4)
                        if stop=="i":await asyncio.sleep(1.1)
                        else:await wait(lambda:get("playing"),25)
                        old=[x for x in peaks if x<get("playing").get("at",now())]
                        data.update(interrupt=stop,ack=delta(ack["at"],issued),residue=delta(old[-1],issued) if old else 0,
                                   after_ack=delta(old[-1],ack["at"]) if old else 0)
                        if stop=="v":
                            await wait(lambda:get("playback_done"),30)
                            data.update(follow=get("user_text").get("text"),followAnswer=get("assistant_text").get("text"),
                                        followHeard=delta(next((x for x in peaks if x>get("playing")["at"]),0),follow))
                    else:
                        await wait(lambda:get("playback_done"),55)
                        data.update(timing=get("m31_timing"))
                    await asyncio.sleep(.55)
                    log(**data)
                for spec in plan.split(","):
                    try:await trial(spec)
                    except Exception as e:
                        log(event="fail",spec=spec,error=type(e).__name__,stage=get("error").get("stage"),
                            asr=get("user_text").get("text"),last=[d["type"] for d in events[-10:]])
                        await ws.send_json(dict(type="interrupt"));await asyncio.sleep(1.3)
            finally:
                h=await health()
                log(event="summary",stats=h.get("render_stats"),video=report(video),audio=report(audio),error=h.get("render_error"))
                await pc.close()
                for t in tasks:t.cancel()
                await asyncio.gather(*tasks,return_exceptions=True)

if __name__=="__main__":asyncio.run(run(sys.argv[1]))
