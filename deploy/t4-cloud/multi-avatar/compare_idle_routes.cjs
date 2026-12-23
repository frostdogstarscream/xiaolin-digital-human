// Only via the locked loopback tunnel to the specified inactive 8775 candidate.
const {chromium}=require('playwright');
const fs=require('node:fs'),path=require('node:path');
const source=fs.readFileSync(path.resolve(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2/demo.js'),'utf8');
const route=source.slice(source.indexOf('function mediaRoute('),source.indexOf('async function connectRtc('));
if(!route.startsWith('function mediaRoute('))throw Error('Missing RTC route helper');
const [release,order='ABBA']=process.argv.slice(2);
if(!/^[a-f0-9]{12}$/.test(release)||!/^[AB]{1,8}$/.test(order))throw Error('Usage: node compare_idle_routes.cjs <candidate-id> [ABBA]');
async function idle({release,group}){
  const start=performance.now();
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const now=()=>performance.now();
  const health=async()=> (await fetch('/api/health')).json();
  const init=await health();
  const flash='qwen-audio-3.1-realtime-flash';
  if(init.release_id!==release||init.model!==flash||init.rtc_state!=='absent'||init.provider_connected||init.wake_listening)throw Error('candidate');
  const ws=new WebSocket('ws://127.0.0.1:8775/ws?scope=network_review_idle');
  let events=[],fatal=false;
  ws.onmessage=e=>{
    const {type,session_id,validation,model,timing}=JSON.parse(e.data);
    events.push({type,session_id,validation,model,timing,at:now()});
    if(type==='error')fatal=true;
  };
  let pcState=()=>'-';
  const wait=async (what,test,timeout=15000)=>{
    const start=now();
    while(!test()){
      if(fatal||ws.readyState===3||now()-start>timeout)throw Error('failed '+what+' ws='+ws.readyState+' state='+pcState()+' count='+events.length);
      await sleep(10);
    }
    return test();
  };
  const get=type=>events.find(e=>e.type===type);
  const ready=await wait('ready',()=>get('ready'));
  if(ready.validation)throw Error('validation');
  const config=await (await fetch('/api/rtc-config')).json();
  const options=window.mediaRoute(config,0,group==='B'?'udp':null,false);
  if(group==='B'&&options.iceTransportPolicy!=='relay')throw Error('UDP relay unavailable');
  const pc=new RTCPeerConnection(options);
  pcState=()=>pc.connectionState;
  const video=document.body.appendChild(document.createElement('video'));
  video.autoplay=true;
  const media=video.srcObject=new MediaStream();
  pc.ontrack=e=>media.addTrack(e.track);
  for(const kind of ['audio','video'])pc.addTransceiver(kind,{direction:'recvonly'});
  await pc.setLocalDescription(await pc.createOffer());
  for(let i=0;i<60&&pc.iceGatheringState!=='complete';i++)await sleep(100);
  const offer=await fetch('/api/offer',{method:'POST',headers:{'Content-Type':'application/json',
    'X-Demo-Session':ready.session_id},body:JSON.stringify(pc.localDescription)});
  if(!offer.ok)throw Error('offer '+offer.status);
  await pc.setRemoteDescription(await offer.json());
  await wait('ICE',()=>pc.connectionState==='connected',25000);
  video.play().catch(()=>{});
  await wait('video',()=>video.videoWidth>0,22000);
  if(video.videoWidth!==1080||video.videoHeight!==1920)throw Error('dimensions');

  // Export cumulative counters only. Never persist connection addresses or ICE credentials.
  const label=document.createElement('span');
  const stop=window.AvatarPerformance?.watch({pc,ws},video,label);
  const readings=[];
  let seq=0,lastFrame=now(),maxFrameGap=0;
  video.requestVideoFrameCallback(function count(){
    const t=now();
    maxFrameGap=Math.max(maxFrameGap,t-lastFrame);
    lastFrame=t;seq++;
    video.requestVideoFrameCallback(count);
  });
  for(let n=0;n<11;n++){
    const snap=await pc.getStats();
    const point={elapsed:Math.round(now()-start),presented:seq,gap:Math.round(Math.max(maxFrameGap,now()-lastFrame))};
    for(const s of snap.values()){
      if(s.type==='inbound-rtp'){
        if(point[s.kind])throw Error('multiple streams');
        point[s.kind]=[s.ssrc,s.packetsReceived,s.packetsLost,s.bytesReceived,s.framesDecoded,
          s.framesReceived,s.nackCount,s.pliCount,s.freezeCount,s.keyFramesDecoded];
      }
      if(s.type==='transport'&&s.selectedCandidatePairId){
        const pair=snap.get(s.selectedCandidatePairId),lc=snap.get(pair.localCandidateId);
        point.pair=[lc.candidateType,lc.protocol,lc.relayProtocol,pair.currentRoundTripTime];
      }
    }
    if(!point.pair||!point.video||!point.audio)throw Error('incomplete RTC stats');
    readings.push(point);
    if(n<10)await sleep(1000);
  }
  if(stop){
    stop();
    const mon=(await health()).media_monitor;
    console.log('MONITOR',JSON.stringify([mon?.windows,mon?.age_ms,mon?.stalled,
      mon?.latest?.decoded_fps,mon?.latest?.video_received,mon?.latest?.state,!!label.textContent]));
  }
  ws.close();pc.close();
  return readings.map(r=>{
    if(r.audio[0]!==readings[0].audio[0]||r.video[0]!==readings[0].video[0])throw Error('stream changed');
    return [r.elapsed,r.presented,...r.audio.slice(1,3),...r.video.slice(1,10),...r.pair,r.gap];
  });
}

(async()=>{
  const b=await chromium.launch({channel:'chrome',headless:true,args:['--autoplay-policy=no-user-gesture-required']});
  try{
    for(const group of order){
      const page=await b.newPage();
      try{
        await page.goto('http://127.0.0.1:8775/api/health',{waitUntil:'domcontentloaded',timeout:9000});
        await page.evaluate(()=>document.body.replaceChildren());
        await page.addScriptTag({content:route});
        if(process.env.IDLE_VERIFY_MONITOR==='1'){
          page.on('console',msg=>{if(msg.text().startsWith('MONITOR '))console.log(msg.text());});
          const expected=fs.readFileSync(path.resolve(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2/performance_monitor.js'),'utf8').replace(/\r/g,'').trim();
          const served=(await (await page.request.get('http://127.0.0.1:8775/demo.js',{timeout:6000})).text()).replace(/\r/g,'').trim();
          if(!served.startsWith(expected))throw Error('monitor source mismatch');
          await page.addScriptTag({content:served.slice(0,expected.length)});
        }
        const rows=await page.evaluate(idle,{release,group});
        console.log(JSON.stringify({group,rows}));
      }catch(e){
        console.error('invalid',group,String(e.message).split('\n')[0].slice(0,78));
        process.exitCode=1;
      }finally{
        await page.close();
        await new Promise(r=>setTimeout(r,1600));
      }
      if(process.exitCode)break;
    }
  }finally{await b.close()}
})().catch(e=>{console.error(e.name,String(e.message).slice(0,65));process.exitCode=1;});
