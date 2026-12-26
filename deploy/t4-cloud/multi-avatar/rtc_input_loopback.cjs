'use strict';
// In-memory silence only. No permissions, microphone, WebSocket, external page
// or model. Use the same receive-only synthetic pair as the connection checks.
const fs=require('node:fs');
const path=require('node:path');
const {start}=require('./rtc_snapshot_loopback.cjs');

async function run({arm,ms,scenario,duration}){
  const wait=ms=>new Promise(r=>setTimeout(r,ms));
  const later=async t=>{while(performance.now()<t)await wait(Math.max(1,t-performance.now()));};
  const q=window.qwenDemo, {pc,ws}=q, video=document.querySelector('#avatar');
  const context=new AudioContext(), tone=context.createConstantSource();
  const source=context.createMediaStreamDestination();
  tone.offset.value=0;tone.connect(source);tone.start();
  await context.resume();
  ws.bufferedAmount=0;
  Object.assign(q,{session:'trial',avatarId:'left',wantMic:true});
  const capture=new AvatarCaptureSession();
  let valid=true,current=null,duplicate=0,wrong=0,reads=0,rejected=0;
  const counters=()=>({packets:0,forwarded:0});
  const before=counters(),masked=counters(),revoked=counters(),after=counters();
  let segment=before,gate,changeTime=null,lastAccepted=null,latestAge=null;
  const startFrames=window.trialFrames.at(-1)[0];
  try{
    await capture.start({owner:ws,connected:()=>q.pc===pc&&q.ws===ws&&ws.readyState===1,
      acquire:async()=>source.stream,prepare:mic=>capture.openGraph(mic,ms),
      ended:()=>{valid=false;}});
    const mic=q.mic=capture.current;
    gate=AvatarStandbyInput.guard(AvatarMediaGrace,pc,q,video,()=>valid);
    const listen=()=>q.mic===mic&&q.listening;
    capture.listen(mic,{listening:listen,ready:()=>q.ready||(arm==='B'&&gate.allowed()),
      floor:()=>-40,volume:()=>{},latency:{input(){}},
      send:pcm=>{
        if(!current||current.pcm!==pcm||pcm.byteLength!==ms*32){wrong++;return;}
        if(current.sent)duplicate++;
        current.sent=true;segment.forwarded++;
        if(segment===revoked)latestAge=Math.ceil(performance.now()-lastAccepted);
      }});
    const handler=mic.worklet.port.onmessage;
    mic.worklet.port.onmessage=e=>{
      if(!e.data?.pcm)return;
      segment.packets++;
      current={pcm:e.data.pcm,sent:false};
      try{handler(e);}finally{current=null;}
    };
    const poll=async()=>{
      const accept=gate.begin();
      const stats=await pc.getStats();
      reads++;
      if(!accept||!accept(stats))rejected++;
      else lastAccepted=performance.now();
    };
    // Both arms feed identical stats to a shadow gate. Only B can use it.
    await wait(350);
    await poll();await wait(400);await poll();
    function state(v){
      Object.defineProperty(pc,'connectionState',{configurable:true,value:v});
      q.ready=pc.connectionState==='connected';
      gate.change();
    }
    const eligible=before.packets>0&&pc.connectionState==='connected'&&rejected===0;
    const begin=performance.now();
    segment=masked;
    state('disconnected');
    const events=[];
    for(let at=400;at<duration;at+=400)events.push([at,'sample']);
    if(duration>1800)events.push([1800,'connecting']);
    if(scenario!=='flow')events.push([1050,'cut']);
    for(const [at,action] of events.sort((a,b)=>a[0]-b[0])){
      await later(begin+at);
      if(action==='sample'){
        if(segment!==revoked||scenario!=='stale')await poll();
      }else if(action==='connecting')state('connecting');
      else{
        changeTime=performance.now();
        if(scenario==='owner')valid=false;
        else if(scenario==='muted')source.stream.getAudioTracks()[0].enabled=false;
        else if(scenario==='backlog')ws.bufferedAmount=16384;
        else if(scenario==='ice')Object.defineProperty(pc,'iceConnectionState',{configurable:true,value:'disconnected'});
        else if(scenario!=='stale')throw Error('unknown scenario');
        segment=revoked;
      }
    }
    await later(begin+duration);
    const elapsed=Math.round(performance.now()-begin);
    delete pc.connectionState;
    delete pc.iceConnectionState;
    gate.stop();
    // Only the unchanged owner may go back to ordinary admission.
    segment=after;q.ready=scenario==='flow'&&pc.connectionState==='connected';
    await wait(350);
    return {arm,ms,scenario,eligible,elapsed,before,masked,revoked,after,duplicate,wrong,reads,rejected,latestAge,
      changedMs:changeTime===null?null:Math.round(changeTime-begin),
      frames:window.trialFrames.at(-1)[0]-startFrames};
  }finally{
    gate?.stop();capture.stop();tone.stop();await context.close();
    delete pc.connectionState;delete pc.iceConnectionState;
  }
}

function plan(kind){
  const trials=[];
  const add=(arm,ms,scenario,duration)=>trials.push({arm,ms,scenario,duration});
  if(kind==='smoke'){
    for(const arm of 'AB')add(arm,40,'flow',2000);
  }else if(kind==='main'){
    for(const ms of [20,40,100])for(const arm of (ms===40?'BAAB':'ABBA'))add(arm,ms,'flow',4000);
  }else if(kind==='limits'){
    for(const scenario of ['owner','muted','ice','backlog','stale'])add('B',20,scenario,2400);
  }else throw Error('choose smoke, main or limits');
  return trials;
}

function evaluate(trial,row){
  const issues=[];
  const {duration,arm,ms,scenario}=trial;
  const stable=s=>s?.packets>0&&s.forwarded===s.packets;
  if(!row||row.arm!==arm||row.ms!==ms||row.scenario!==scenario)return ['identity'];
  if(!row.eligible||!stable(row.before)||row.duplicate||row.wrong||
     row.frames<duration*0.01||Math.abs(row.elapsed-duration)>120)issues.push('setup');
  if(scenario==='flow'){
    if(Math.abs(row.masked.packets-duration/ms)>Math.max(3,0.05*duration/ms)||
       row.rejected||!stable(row.after))issues.push('coverage');
    if(arm==='A'?row.masked.forwarded!==0:!stable(row.masked))issues.push('masked');
  }else{
    if(!stable(row.masked)||!(row.revoked.packets>0)||row.after.forwarded||
       Math.abs(row.changedMs-1050)>100||Math.abs(row.masked.packets-1050/ms)>5||
       Math.abs(row.revoked.packets-(duration-1050)/ms)>6)issues.push('control');
    if(scenario==='stale'){
      // Last successful sample was around 800 ms. A read is fresh for 620 ms.
      if(row.revoked.forwarded===row.revoked.packets||
         (row.revoked.forwarded>0&&(!Number.isInteger(row.latestAge)||row.latestAge<0||row.latestAge>620)))
        issues.push('expiry');
    }else if(row.revoked.forwarded)issues.push('withdrawal');
  }
  return issues;
}

async function exercise(kind,modules){
  const {chromium}=require('playwright');
  const browser=await chromium.launch({channel:'msedge',headless:true,
    args:['--disable-background-networking','--no-first-run','--mute-audio','--autoplay-policy=no-user-gesture-required']});
  const result={kind,version:browser.version(),rows:[]};
  try{
    for(const trial of plan(kind)){
      const page=await browser.newPage({permissions:[],serviceWorkers:'block'});
      try{
        // A local fulfilled document gives the worklet a secure context.
        const origin='https://standby.invalid/';
        await page.route('**/*',route=>route.request().url()===origin?
          route.fulfill({status:200,contentType:'text/html',body:'<!doctype html><title>Receiver lab</title><body>'}):route.abort());
        await page.goto(origin);
        for(const content of modules)await page.addScriptTag({content});
        await page.evaluate(start);
        const row=await page.evaluate(run,trial);
        await page.evaluate(()=>window.stopProbe());
        row.issues=evaluate(trial,row);
        result.rows.push(row);
      }finally{await page.close();}
    }
  }finally{await browser.close();}
  return result;
}
function modules(){
  return [path.resolve(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2/capture_session.js'),
    path.join(__dirname,'rtc_media_grace.cjs'),path.join(__dirname,'rtc_standby_input.cjs')]
    .map(f=>fs.readFileSync(f,'utf8'));
}
module.exports={exercise,plan,run,evaluate,modules};
if(require.main===module)exercise(process.argv[2],modules()).then(result=>{
  console.log(JSON.stringify(result));
  if(result.rows.some(r=>r.issues.length))process.exitCode=2;
}).catch(error=>{console.error(error);process.exitCode=1;});
