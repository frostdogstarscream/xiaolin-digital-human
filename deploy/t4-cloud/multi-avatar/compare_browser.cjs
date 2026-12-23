// Run via node only with the loopback tunnel, validation lock and synthetic fixtures.
const fs=require('node:fs'), path=require('node:path'), crypto=require('node:crypto');
const {chromium}=require('playwright');
const [folder,release,order='ABBA',route='auto',mode='buffer']=process.argv.slice(2);
// A/B denotes buffer target by default. For encoder trials it denotes two isolated
// server presets. Endpoint trials hold one encoder preset and vary only turn detection.
if(!['buffer','--encoder-abba','--quality-abba','--bounded-abba','--packet-abba','--endpoint-abba'].includes(mode))throw Error('Unknown comparison');
const encoder=mode!=='buffer';
if(encoder&&(order!=='ABBA'||route!=='auto'))throw Error('Encoder validation requires ABBA auto');
if(!/^[a-f0-9]{12}$/.test(release)||!/^[AB]{1,4}$/.test(order))throw Error('bad parameters');
const hashes=[
  "8201ca7045f43967dcb957cbabc0fb8087521c73c9ebfcc24805005dc95791dc",
  "3b90b56104cb5702d1daa52e705a531f51f3152030f2d660c76c88a9ded13664",
  "594dcaae7a1a2016a72f3c80e1b76b628d01a183edaa971903d99aa86b3a81d4",
  "dbe54bf61664e44deb0a293cab809340e9a1847ae4dfd5f374a05b779897601c",
  "08adcd8f57d1a69cfc925652c2e54f03764ae5d9933927067300b04b287bec98"
];
const clips=hashes.map((digest,q)=>{
  const data=fs.readFileSync(path.join(folder,'q'+q+'.pcm'));
  if(crypto.createHash('sha256').update(data).digest('hex')!==digest)throw Error('fixture mismatch');
  return data.toString('base64');
});
const source=fs.readFileSync(path.resolve(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2/demo.js'),'utf8');
const worklet=source.split('const micProcessorCode = `')[1].split('`;')[0];

async function measure({clips,release,order,worklet,route,encoder,trial,mode}){
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const now=()=>performance.now();
  const health=async()=> (await fetch('/api/health')).json();
  const init=await health();
  const flash='qwen-audio-3.1-realtime-flash';
  if(init.release_id!==release||init.model!==flash||init.rtc_state!=='absent'||init.provider_connected||init.wake_listening)throw Error('candidate');
  const ws=new WebSocket('ws://127.0.0.1:8775/ws?scope=xiaolin_validation');
  let events=[],fatal=false;
  ws.onclose=e=>window.report({closed:e.code});
  ws.onopen=()=>window.report({opened:true});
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
  if(!ready.validation)throw Error('validation');
  const config=await (await fetch('/api/rtc-config')).json();
  if(route==='udp')for(const server of config.iceServers)server.urls=[].concat(server.urls).map(u=>u.replace('transport=tcp','transport=udp'));
  const pc=new RTCPeerConnection({...config,iceTransportPolicy:route==='auto'?'all':'relay'});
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
  const bounded=mode==='--bounded-abba';
  const packetTest=mode==='--packet-abba';
  const monitor=window.AvatarPerformance;
  const target=bounded&&order==='B'?monitor.trialBuffer(pc,ready):null;
  let previous,busy=false,backoffMs=null;
  const started=now(),windows=[];
  const sample=bounded||packetTest?setInterval(async()=>{
    if(busy||pc.connectionState!=='connected'||document.hidden)return;
    busy=true;
    try{
      const current=monitor.snapshot(await pc.getStats());
      const row=monitor.measure(previous,current);
      previous=current;
      if(row){
        windows.push(row);
        target?.observe(row);
        if(target&&!target.active&&backoffMs===null)backoffMs=Math.round(now()-started);
      }
    }catch{previous=null;target?.restore();}finally{busy=false;}
  },500):null;
  function percentile(values,p){
    const a=values.filter(Number.isFinite).sort((a,b)=>a-b);
    return a.length?Math.round(a[Math.ceil(a.length*p)-1]):null;
  }
  const frames=[];
  if(encoder)video.requestVideoFrameCallback(function count(){
    frames.push(now());
    video.requestVideoFrameCallback(count);
  });
  const ctx=new AudioContext();
  await ctx.resume();
  const url=URL.createObjectURL(new Blob([worklet],{type:'text/javascript'}));
  await ctx.audioWorklet.addModule(url);
  URL.revokeObjectURL(url);
  const meter=new AudioWorkletNode(ctx,'reply-meter'),gain=ctx.createGain();
  gain.gain.value=0;
  ctx.createMediaStreamSource(media).connect(meter).connect(gain).connect(ctx.destination);
  const peaks=[];
  meter.port.onmessage=({data})=>peaks.push(now()+data-ctx.currentTime*1000);
  const stats=async()=>{
    const result={};
    const snapshot=await pc.getStats();
    for(const r of snapshot.values()){
      if(r.type==='inbound-rtp')result[r.kind]=r;
      if(r.type==='transport'&&r.selectedCandidatePairId){
        const pair=snapshot.get(r.selectedCandidatePairId);
        result.rtt=pair.currentRoundTripTime;
        const local=snapshot.get(pair.localCandidateId);
        result.path=[local?.candidateType,local?.protocol,local?.relayProtocol,snapshot.get(pair.remoteCandidateId)?.candidateType];
      }
    }
    return result;
  };
  const supported=pc.getReceivers().every(r=>'jitterBufferTarget' in r);
  await window.report({connected:true,path:(await stats()).path,width:video.videoWidth,height:video.videoHeight,supported,
    base_ms:ctx.baseLatency*1000,output_ms:ctx.outputLatency*1000});
  if(!encoder&&!supported&&order.includes('B'))throw Error('target unsupported');
  let batch=0;
  for(const group of order){
    for(const r of pc.getReceivers())if(!encoder&&supported)r.jitterBufferTarget=group==='B'?0:null;
    events=[];
    const endpoint=mode==='--endpoint-abba'&&group==='B';
    const controls={type:'validation_connect',vad_ms:600,timing_mode:'fast'};
    if(mode==='--endpoint-abba')controls.adaptive_endpoint=endpoint;
    ws.send(JSON.stringify(controls));
    if((await wait('model',()=>get('provider_ready'))).model!==flash)throw Error('model');
    await sleep(1700);
    const questions=bounded||mode==='--quality-abba'?[3,1,4,3]:
      mode==='--endpoint-abba'?[3,1,4]:encoder?[3,1]:Array.from({length:5},(_,j)=>(j+Math.floor(batch/2))%5);
    for(const [position,q] of questions.entries()){
      const data=Uint8Array.from(atob(clips[q]),c=>c.charCodeAt(0));
      const first=await stats(),before=video.getVideoPlaybackQuality();
      peaks.length=0;events=[];
      const t=now(),end=t+data.length/32,clockOffset=t-ctx.currentTime*1000;
      const block=packetTest&&group==='B'?640:1280;
      let offset=0;
      for(;offset<data.length+64000;offset+=block){
        await sleep(Math.max(0,t+(offset+block)/32-now()));
        if(get('speech_stopped'))break;
        const part=new Uint8Array(block);part.set(data.subarray(offset,offset+block));ws.send(part);
      }
      const play=await wait('playing',()=>get('playing'));
      const atPlay=encoder?await stats():null;
      await wait('end',()=>get('playback_done'),25000);
      await wait('response',()=>get('response_done'));
      for(let n=0;n<100&&!peaks.length;n++)await sleep(50);
      await sleep(850);
      const last=await stats(),m=play.timing;
      if(mode==='--endpoint-abba'&&m.adaptive_endpoint!==endpoint)throw Error('endpoint not acknowledged');
      if((bounded||packetTest||mode==='--quality-abba')&&m.adaptive_endpoint)throw Error('unexpected endpoint');
      if(!m.validation||m.tool_used||m.model!==flash||m.source!=='voice'||m.vad_ms!==600||
         offset<data.length||!peaks.length||peaks[0]<end||events.filter(e=>e.type==='playing').length!==1)
        {await window.report({invalid:true,trial,position,group,q,flags:[!!m.validation,!!m.tool_used,m.model===flash,m.source==='voice',m.vad_ms===600],
              sent:offset-data.length,peaks:peaks.length,first:peaks[0]-end,
              playing:events.filter(e=>e.type==='playing').length,paused:video.paused,ctx:ctx.state,
              packets:last.audio.packetsReceived,lost:last.audio.packetsLost,concealed:last.audio.concealedSamples,decoded:last.video.framesDecoded,energy:last.audio.totalAudioEnergy});
          if(encoder)break;
          throw Error('bad trial');}
      const row={batch,group,q,heard:Math.round(peaks[0]-end),stop:Math.round(get('speech_stopped').at-end),
        generate:m.stop_to_pcm_ms,play:Math.round((m.track_mono-m.pcm_mono)*1000),
        notice:Math.round(peaks[0]-play.at),rtt:Math.round(last.rtt*1000)};
      for(const kind of ['audio','video']){
        const delta=k=>last[kind][k]-first[kind][k];
        row[kind+'_buffer']=Math.round(delta('jitterBufferDelay')*1000/delta('jitterBufferEmittedCount'));
        row[kind+'_lost']=delta('packetsLost');
        if(kind==='video'){
          row.fps=+(1000*delta('framesDecoded')/delta('timestamp')).toFixed(2);
          row.decode_ms=+(1000*delta('totalDecodeTime')/delta('framesDecoded')).toFixed(2);
          row.drop=delta('framesDropped');row.freeze=delta('freezeCount');
        }else row.concealed=delta('concealedSamples');
      }
      if(encoder){
        if(first.video.ssrc!==last.video.ssrc||first.audio.ssrc!==last.audio.ssrc)throw Error('stream changed');
        const from=peaks[0],until=peaks.at(-1)+20;
        const f=frames.filter(t=>t>=from&&t<until);
        const steps=[from,...f,until];
        if(bounded||packetTest){
          const quality=video.getVideoPlaybackQuality(),intervals=f.slice(1).map((t,i)=>t-f[i]);
          Object.assign(row,{packet_ms:block/32,target_active:!!target?.active,backoff_ms:backoffMs,
            display_total:quality.totalVideoFrames-before.totalVideoFrames,
            display_dropped:quality.droppedVideoFrames-before.droppedVideoFrames,
            speech_gap_p95:percentile(intervals,.95),speech_gap_p99:percentile(intervals,.99)});
        }
        const diff=s=>Math.round(s.video.estimatedPlayoutTimestamp-s.audio.estimatedPlayoutTimestamp);
        Object.assign(row,{trial,position,adaptive:m.adaptive_endpoint===true,
          endpoint_path:['fast','hold','normal','fallback','pass'].includes(m.endpoint_path)?m.endpoint_path:null,
          endpoint_wait_ms:Number.isFinite(m.endpoint_wait_ms)?m.endpoint_wait_ms:null,
          endpoint_asr_ms:Number.isFinite(m.endpoint_asr_ms)?m.endpoint_asr_ms:null,
          endpoint_resumes:Number.isFinite(m.endpoint_resumes)?m.endpoint_resumes:null,
          relay:last.path?.[2],speech_ms:Math.round(until-from),
          presented:f.length,presented_fps:+(1000*f.length/(until-from)).toFixed(2),
          speech_gap:Math.round(Math.max(...steps.slice(1).map((v,i)=>v-steps[i]))),
          clock_drift_ms:Math.round(now()-ctx.currentTime*1000-clockOffset),
          av_at_play_ms:diff(atPlay),av_at_end_ms:diff(last),
          media_window_ms:Math.round(last.video.timestamp-first.video.timestamp),
          video_received:last.video.packetsReceived-first.video.packetsReceived,
          video_keyframes:last.video.keyFramesDecoded-first.video.keyFramesDecoded,
          audio_received:last.audio.packetsReceived-first.audio.packetsReceived,
          nack:last.video.nackCount-first.video.nackCount,pli:last.video.pliCount-first.video.pliCount,
          kbps:Math.round((last.video.bytesReceived-first.video.bytesReceived)*8/(last.video.timestamp-first.video.timestamp))});
      }
      await window.report(row);
      await sleep(450);
    }
    events=[];ws.send(JSON.stringify({type:'stop'}));await wait('stop',()=>get('provider_stopped'));
    batch++;
  }
  if(bounded||packetTest){
    clearInterval(sample);
    const {video:r,audio:a}=await stats(),q=video.getVideoPlaybackQuality();
    const gaps=frames.slice(1).map((v,i)=>v-frames[i]);
    await window.report({cumulative:true,arm:order,trial,backoff_ms:backoffMs,target_active:!!target?.active,
      elapsed_ms:Math.round(now()-started),display_total:q.totalVideoFrames,display_dropped:q.droppedVideoFrames,
      received:r.framesReceived,decoded:r.framesDecoded,dropped:r.framesDropped,freezes:r.freezeCount,
      lost:r.packetsLost,audio_lost:a.packetsLost,nack:r.nackCount,pli:r.pliCount,keyframes:r.keyFramesDecoded,
      frame_gap_p95:percentile(gaps,.95),frame_gap_p99:percentile(gaps,.99),max_gap:percentile(gaps,1),
      windows:windows.length,audio_buffer_p95:percentile(windows.map(w=>w.audio_buffer_ms),.95),
      video_buffer_p95:percentile(windows.map(w=>w.video_buffer_ms),.95),
      rtt_p95:percentile(windows.map(w=>w.rtt_ms),.95)});
    target?.restore();
  }
  const {alignment_checks,alignment_errors,speech_gaps}= (await health()).render_stats;
  await window.report({alignment_checks,alignment_errors,speech_gaps});
  ws.close();pc.close();await ctx.close();
}

(async()=>{
  const browser=await chromium.launch({channel:'chrome',headless:true,args:['--autoplay-policy=no-user-gesture-required']});
  try{
    // Each encoder run starts fresh. Only --bounded-abba adds paired receiver hints to B.
    for(const [trial,sequence] of (encoder?[...order]:[order]).entries()){
    const page=await browser.newPage();
    const debug=await page.context().newCDPSession(page);
    debug.on('Network.webSocketHandshakeResponseReceived',e=>console.log('WS HTTP',e.response.status));
    debug.on('Network.webSocketFrameError',e=>console.log('WS detail',e.errorMessage.replace(/[^a-zA-Z0-9 ._:]/g,'').slice(0,85)));
    await debug.send('Network.enable');
    page.on('console',m=>{const code=m.text().match(/response code: (\d+)/);if(code)console.log('WS status',code[1]);});
    page.on('pageerror',e=>console.log('script',e.name));
    await page.exposeFunction('report',o=>console.log('RESULT',JSON.stringify(o)));
    // Use a real same-origin navigation so Chrome can classify the loopback address.
    await page.goto('http://127.0.0.1:8775/api/health',{waitUntil:'domcontentloaded',timeout:9000});
    await page.evaluate(()=>document.body.replaceChildren());
    if(mode==='--bounded-abba'||mode==='--packet-abba'){
      const expected=fs.readFileSync(path.resolve(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2/performance_monitor.js'),'utf8').replace(/\r/g,'').trim();
      const served=(await (await page.request.get('http://127.0.0.1:8775/demo.js',{timeout:6000})).text()).replace(/\r/g,'').trim();
      if(!served.startsWith(expected))throw Error('monitor source mismatch');
      await page.addScriptTag({content:served.slice(0,expected.length)});
    }
    await page.evaluate(measure,{clips,release,order:sequence,worklet,route,encoder,trial,mode});
    await page.close();
    if(encoder)await new Promise(resolve=>setTimeout(resolve,2200));
    }
  }finally{await browser.close();}
})().catch(e=>{console.error(String(e.message).split('\n')[0].slice(0,120));process.exitCode=1;});
