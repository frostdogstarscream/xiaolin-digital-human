// CLI probe following the project's compare_browser.cjs. No real microphone or user profile.
const fs=require('fs'),path=require('path'),crypto=require('crypto');
const {chromium}=require('playwright');
const [dir,label,plan,route='auto']=process.argv.slice(2);
const read=name=>fs.readFileSync(path.join(dir,name));
const meta=JSON.parse(read("clips.json"));
const trials=plan.split(',').map(x=>{
 const [,arm,num,stop]=x.match(/^([AB])(\d+)([iv]?)$/);
 const bytes=read('q'+num+'.pcm');
 if(crypto.createHash('sha256').update(bytes).digest('hex')!==meta[num].sha256)throw Error("fixture");
 return {arm:arm==='A'?'legacy':'m3',num:+num,stop,pcm:bytes.toString('base64')};
});
async function run({trials,route}){
 const sleep=ms=>new Promise(r=>setTimeout(r,ms)),now=()=>performance.now();
 const health=async()=>await(await fetch('/api/health')).json();
 let h=await health();
 if(h.release_id!=='m31-peizong'||h.avatar_id!=='peizong'||h.dialogue_mode!=='fay_agent'||h.rtc_state!=='absent')throw Error('not isolated '+h.rtc_state);
 const ws=new WebSocket('ws://127.0.0.1:18771/ws?scope=m31');
 const send=(type,obj={})=>ws.send(JSON.stringify({type,...obj}));
 let events=[],peaks=[],frames=[],fatal;
 const wait=async(name,fn,limit=15000)=>{
   let until=now()+limit;
   while(!fn()){
     if(fatal||now()>until||ws.readyState===3)throw Error(name+' '+(fatal||'timeout')+' '+events.slice(-8).map(e=>e.type));
     await sleep(10);
   }
   return fn();
 };
 ws.onmessage=ev=>{
   const d=JSON.parse(ev.data);
   if(d.type==='error'){fatal=d.stage+':'+d.error_code;}
   if(d.type!=='capability_result')events.push({...d,at:now()});
 };
 const get=kind=>events.find(e=>e.type===kind);
 const ready=await wait('ready',()=>get('ready'));
 const cfg=await(await fetch('/api/rtc-config')).json();
 if(route==='udp')for(const s of cfg.iceServers)s.urls=[].concat(s.urls).map(u=>u.replace('transport=tcp','transport=udp'));
 const pc=new RTCPeerConnection({...cfg,iceTransportPolicy:route==='auto'?'all':'relay'});
 const video=document.createElement('video');
 document.body.replaceChildren(video);
 video.style='width: auto;height:94vh';video.muted=true;video.autoplay=true;
 const media=video.srcObject=new MediaStream();
 pc.ontrack=e=>media.addTrack(e.track);
 for(const kind of ['audio','video'])pc.addTransceiver(kind,{direction:'recvonly'});
 await pc.setLocalDescription(await pc.createOffer());
 for(let i=0;i<60&&pc.iceGatheringState!=='complete';i++)await sleep(100);
 const offer=await fetch('/api/offer',{method:'POST',headers:{'Content-Type':'application/json','X-Demo-Session':ready.session_id},body:JSON.stringify(pc.localDescription)});
 if(!offer.ok)throw Error('offer '+offer.status);
 await pc.setRemoteDescription(await offer.json());
 await wait('ICE',()=>pc.connectionState==='connected',25000);
 await video.play();
 await wait('video',()=>video.videoWidth>0);
 const ctx=new AudioContext();await ctx.resume();
 const meter='class Meter extends AudioWorkletProcessor{constructor(){super();this.n=0;this.s=0}process([a]){let x=a?.[0];if(x)for(let i=0;i<x.length;i++){this.s+=x[i]*x[i];if(++this.n>=sampleRate/100){if(this.s/this.n>=1e-5)this.port.postMessage((currentFrame+i+1-this.n)*1000/sampleRate);this.s=this.n=0}}return true}}registerProcessor("meter",Meter)';
 const url=URL.createObjectURL(new Blob([meter],{type:'text/javascript'}));
 await ctx.audioWorklet.addModule(url);URL.revokeObjectURL(url);
 const m=new AudioWorkletNode(ctx,'meter'),gain=ctx.createGain();gain.gain.value=0;
 ctx.createMediaStreamSource(media).connect(m).connect(gain).connect(ctx.destination);
 m.port.onmessage=({data})=>peaks.push(now()+data-ctx.currentTime*1000);
 function frame(at,f){frames.push([at,f.presentedFrames,f.mediaTime]);video.requestVideoFrameCallback(frame)}
 video.requestVideoFrameCallback(frame);
 async function stats(){
    const report=await pc.getStats(),r={at:now()};
    for(const v of report.values()){
      if(v.type==='inbound-rtp'&&v.kind==='video')for(const k of ['framesReceived','framesDecoded','framesDropped','packetsLost','packetsReceived','freezeCount','totalFreezesDuration','bytesReceived','jitter'])r[k]=v[k]||0;
      if(v.type==='inbound-rtp'&&v.kind==='audio')r.audioLost=v.packetsLost;
      if(v.type==='candidate-pair'&&v.state==='succeeded'&&v.nominated){
        const l=report.get(v.localCandidateId);r.path=[l.candidateType,l.protocol,l.relayProtocol];r.rtt=v.currentRoundTripTime;
      }
    }
    return r;
 }
 await sleep(1800);
 const av=[];
 const timer=setInterval(async()=>{
   const clock={};
   for(const v of (await pc.getStats()).values())if(v.type==='inbound-rtp'&&v.estimatedPlayoutTimestamp>0)clock[v.kind]=v.estimatedPlayoutTimestamp;
   if(clock.audio&&clock.video)av.push(clock.audio-clock.video);
 },250);
 const baseline=await stats();frames=[];
 await window.save({event:'connected',browser:navigator.userAgent,visibility:document.visibilityState,width:video.videoWidth,height:video.videoHeight,path:baseline.path,rate:ctx.sampleRate});
 const round=n=>Number.isFinite(n)?Math.round(n*10)/10:null;
 const delta=(a,b)=>round(a-b);
 const gapStats=(snap,end,list)=>{
    const times=[snap.at,...list.map(x=>x[0]),end.at];
    const gaps=times.slice(1).map((x,i)=>x-times[i]).sort((a,b)=>a-b);
    const seconds=(end.at-snap.at)/1000;
    const count=k=>end[k]-snap[k];
    const fps=n=>Math.round(n*1000)/1000;
    return {seconds:round(seconds),decoded:fps(count('framesDecoded')/seconds),presented:list.length<2?0:fps((list.at(-1)[1]-list[0][1]+1)/seconds),
    callbacks:list.length,over80:gaps.filter(x=>x>80).length,p99:round(gaps[Math.ceil(gaps.length*.99)-1]),max:round(gaps.at(-1)),
    dropped:count('framesDropped'),lost:count('packetsLost'),audioLost:count('audioLost'),received:count('packetsReceived'),freezes:count('freezeCount'),freezeSeconds:round(count('totalFreezesDuration')),rtt:round(end.rtt*1000)};
 };
 async function ask(t,follow=false){
    const {num,pcm,stop,arm}=t;
    events=[];peaks=[];
    if(!follow){send('m31',{arm});await wait('arm',()=>get('armed'));events=[];}
    const start=await stats(),index=frames.length;
    const raw=Uint8Array.from(atob(pcm),x=>x.charCodeAt(0)),t0=now();
    let tail;
    for(let offset=0;offset<raw.length+32000;offset+=1280){
       const part=new Uint8Array(1280);part.set(raw.subarray(offset,offset+1280));
       await sleep(Math.max(0,t0+(offset+1280)/32-now()));
       ws.send(part);
       if(offset<raw.length)tail=now()-(offset+1280-raw.length)/32;
       if(get('speech_stopped'))break;
    }
    const utterance=await wait('ASR',()=>get('user_text'),5000);
    const play=await wait('playing',()=>get('playing'),45000);
    const first=await wait('peak',()=>peaks.find(x=>x>=play.at),12000);
    const contaminated=peaks.some(x=>x<play.at-100);
    let interrupt;
    if(stop){
       await sleep(620);interrupt=now();send('interrupt');
       await wait('interrupt',()=>events.some(e=>e.type==='interrupted'&&e.at>=interrupt));await sleep(1400);
    }else{
       await wait('playback',()=>get('playback_done'),50000);
       await sleep(800);
    }
    await wait('quiet',()=>now()-peaks.at(-1)>800,15000);
    const last=await stats(),timing=get('m31_timing');
    await window.save({event:'turn',num,arm,asr:utterance.text,answer:get('assistant_text')?.text,asrMs:delta(utterance.at,tail),
       started:delta(get('speech_started')?.at,t0),hear:contaminated?null:delta(first,tail),contaminated,play:delta(play.at,tail),
       ack:delta(events.find(e=>e.type==='interrupted'&&e.at>=interrupt)?.at,interrupt),residue:interrupt?round(Math.max(0,peaks.at(-1)+10-interrupt)):null,
       peakWindows:peaks.length,done:!!get('playback_done'),timing,media:gapStats(start,last,frames.slice(index))});
 }
 try{
   for(const trial of trials)await ask(trial);
 }finally{
   const end=await stats(),state=await health();
   clearInterval(timer);
   const offsets=av.map(Math.abs).sort((a,b)=>a-b);
   await window.save({event:'summary',...gapStats(baseline,end,frames),stats:state.render_stats,codec:state.video_codec,render_error:state.render_error,
     offsets:av.length,avMedian:round(offsets[Math.floor(offsets.length/2)]),avP95:round(offsets[Math.floor(offsets.length*.95)]),
     last:events.slice(-10).map(e=>e.type),fatal});
   ws.close();pc.close();await ctx.close();
 }
}
(async()=>{
 const br=await chromium.launch({channel:'chrome',headless:true,args:['--autoplay-policy=no-user-gesture-required','--disable-background-timer-throttling']});
 try{
  const page=await br.newPage({viewport:{width:960,height:1040}});
  await page.exposeFunction("save",row=>{
   fs.appendFileSync(path.join(dir,label+'.jsonl'),JSON.stringify(row)+'\n');
   console.log(row.event,row.num,row.arm,row.hear,row.presented,row.fatal||'');
  });
  await page.goto('http://127.0.0.1:18771/api/health',{timeout:12000});
  await page.evaluate(run,{trials,route});
 }finally{await br.close()}
})().catch(e=>{console.error(e.message.split('\n')[0].slice(0,200));process.exitCode=1});
