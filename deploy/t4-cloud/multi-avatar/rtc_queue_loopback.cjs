'use strict';
// This trial stores only worklet tick ordinals. Offline validation maps those
// indices to locally synthesized markers after the browser has closed.
const {start}=require('./rtc_snapshot_loopback.cjs');
function assets(){
  const fs=require('node:fs'),path=require('node:path');
  const gw=path.resolve(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2');
  return [path.join(gw,'capture_session.js'),path.join(gw,'rtc_media_grace.js'),
          path.join(__dirname,'rtc_entry_queue.cjs')].map(f=>fs.readFileSync(f,'utf8').replace(/\r\n/g,'\n'));
}
function plan(group){
  if(group==='probe')return [[20,100,'flow'],[20,80,'flow'],[100,80,'flow']];
  if(group==='edges')return ['session','role','control','track','missing','identity','late','stopped']
    .map(s=>[20,80,s]);
  if(group==='main')return [20,40,100].flatMap(ms=>[...(ms===40?'BAAB':'ABBA')]
    .map(a=>[ms,a==='A'?100:80,'flow']));
  throw Error('group');
}
async function run([ms,period,scenario]){
  const wait=ms=>new Promise(r=>setTimeout(r,ms));
  const now=()=>performance.now();
  const until=async target=>{while(now()<target)await wait(Math.max(1,target-now()));};
  const q=window.qwenDemo,{pc,ws}=q,video=document.querySelector('#avatar');
  const native=Object.getOwnPropertyDescriptor(RTCPeerConnection.prototype,'connectionState').get;
  const stream=video.srcObject,tracks=stream.getTracks();
  const ctx=new AudioContext(),source=ctx.createConstantSource(),dest=ctx.createMediaStreamDestination();
  source.offset.value=0;source.connect(dest);source.start();await ctx.resume();
  const input=dest.stream.getAudioTracks()[0];
  ws.bufferedAmount=0;
  Object.assign(q,{session:'trial',avatarId:'first',wantMic:true,provider:false});
  const capture=new AvatarCaptureSession();
  const frames=trialFrames.length;
  const ticks=[],deliveries=[];
  let queue,begin,pre=0,reads=0,invalid=0,sendCalls=0,cut=null,beforeCut=null,confirmed=null;
  let alive=true,baseline=null,authorize=false,latest=null,reading=null;
  try{
    await capture.start({owner:ws,connected:()=>q.pc===pc&&q.ws===ws&&ws.readyState===1,
      acquire:async()=>dest.stream,prepare:mic=>capture.openGraph(mic,ms),ended:()=>{alive=false;}});
    const mic=q.mic=capture.current;
    const live=t=>t.readyState==='live'&&t.enabled===true&&t.muted===false;
    function valid(){
      return alive&&q.pc===pc&&native.call(pc)==='connected'&&['connected','completed'].includes(pc.iceConnectionState)&&
        ['connecting','disconnected'].includes(pc.connectionState)&&q.session==='trial'&&q.avatarId==='first'&&
        q.ws===ws&&ws.readyState===1&&ws.bufferedAmount===0&&q.provider===false&&q.wakeState==='waiting'&&
        q.wantMic===true&&q.listening===true&&q.mic===mic&&mic.owner===ws&&mic.active()&&
        mic.stream===dest.stream&&mic.stream.getAudioTracks()[0]===input&&live(input)&&
        !document.hidden&&video.srcObject===stream&&!video.paused&&!video.ended&&video.readyState>=2&&
        stream.getTracks().length===2&&tracks.length===2&&tracks.every(t=>live(t)&&stream.getTracks().includes(t)&&
          pc.getReceivers().some(r=>r.track===t))&&
        (latest===null||now()-latest<=620)&&(reading===null||now()-reading<=180);
    }
    capture.listen(mic,{listening:()=>true,ready:()=>false,floor:()=>-40,volume:()=>{},
      latency:{input(){}},send:()=>{sendCalls++;}});
    const handler=mic.worklet.port.onmessage;
    mic.worklet.port.onmessage=e=>{
      handler(e);
      if(!e.data?.pcm)return;
      if(!queue){pre++;return;}
      if(ticks.length>=3400/ms)return;
      const n=ticks.length;
      if(e.data.pcm.byteLength!==ms*32||!Number.isFinite(e.data.db)||e.data.db> -60){
        invalid++;queue.cancel();return;
      }
      ticks.push(Math.round(now()-begin));
      if(authorize){
        authorize=false;confirmed=Math.round(now()-begin);queue.confirm();
      }
      queue.push(n,e.data.at);
    };
    await wait(400);
    const sample=async()=>{
      const start=reading=now();
      let stats=await pc.getStats();
      reads++;reading=null;
      if(scenario==='identity'&&cut!==null){
        const copy=new Map(stats);
        for(const [id,r]of stats)if(r.type==='inbound-rtp'&&r.kind==='video')
          copy.set(id,{...r,ssrc:(r.ssrc+1)>>>0});
        stats=copy;
      }
      const t=now(),s=AvatarMediaGrace.capture(stats,video,t);
      if(!s||t-start>180||(baseline&&!AvatarMediaGrace.progress(baseline,s))){
        invalid++;alive=false;queue?.cancel();return;
      }
      baseline=s;
      if(queue){
        latest=t;
        if(confirmed===null)authorize=true;else queue.confirm();
      }
    };
    await sample();await wait(40);
    const mask=value=>Object.defineProperty(pc,'connectionState',{configurable:true,value});
    mask('disconnected');q.ready=false;begin=now();
    queue=AvatarEntryQueue.queue(ms,period,valid,(i,t)=>deliveries.push([i,Math.round(t-begin)]));
    const flow=scenario==='flow';
    for(const t of [240,380,640,1040,1440,1800,1840,2240,2640,3040,3440,3840]){
      if(!flow&&t>1040)break;
      await until(begin+t);
      if(t===1800){mask('connecting');continue;}
      if(t===380){
        if(flow)continue;
        cut=Math.round(now()-begin);beforeCut=deliveries.length;
        if(scenario==='session')q.session='next';
        if(scenario==='role')q.avatarId='second';
        if(scenario==='control')ws.bufferedAmount=1;
        if(scenario==='track')input.enabled=false;
        continue;
      }
      if(scenario==='missing'||scenario==='late'&&t===240||scenario==='stopped'&&t>240)continue;
      await sample();
    }
    await until(begin+(flow?4050:1250));
    const state=queue.state();
    queue.close();
    const before=deliveries.length;await wait(80);
    return {ms,period,scenario,pre,reads,invalid,cut,beforeCut,confirmed,sendCalls,ticks,deliveries,state,
            stray:deliveries.length-before,frames:trialFrames.length-frames,connected:native.call(pc)==='connected'};
  }finally{
    queue?.close();capture.stop();source.stop();dest.stream.getTracks().forEach(t=>t.stop());
    delete pc.connectionState;await ctx.close();
  }
}
function assess([ms,period,scenario],r){
  const issues=[];
  if(r.ms!==ms||r.period!==period||r.scenario!==scenario||r.pre<2||!r.connected||r.frames<20||
     r.sendCalls||r.stray||r.state.peak>400||r.state.delivered!==r.deliveries.length)issues.push('scope');
  for(let n=0;n<r.deliveries.length;n++){
    const [i,t]=r.deliveries[n];
    if(i!==n||t<r.ticks[i]||t-r.ticks[i]>401||t<r.confirmed||
       (i&&t-r.deliveries[i-1][1]<ms*period/100-1)){issues.push('order');break;}
  }
  if(scenario==='flow'){
    if(r.state.ended||r.state.waiting||r.invalid||r.ticks.length!==3400/ms||
       r.deliveries.length!==r.ticks.length||!(r.confirmed>=230&&r.confirmed<=400))issues.push('flow');
  }else{
    if(!r.state.ended||r.state.waiting||r.cut<370||r.cut>470)issues.push('close');
    const last=r.deliveries.at(-1)?.[1];
    if(['session','role','control','track'].includes(scenario)&&
       r.beforeCut!==r.deliveries.length)issues.push('post-cut');
    if(['missing','late'].includes(scenario)){
      if(r.deliveries.length)issues.push('unauthorized');
    }else if(!r.deliveries.length||last>=({identity:710,stopped:930}[scenario]??r.cut+1)){
      issues.push('revocation');
    }
  }
  return issues;
}
async function exercise(group,sources){
  const {chromium}=require('playwright');
  const browser=await chromium.launch({channel:'msedge',headless:true,
    args:['--disable-background-networking','--no-first-run','--mute-audio','--autoplay-policy=no-user-gesture-required']});
  const result={group,version:browser.version(),blocked:0,rows:[]};
  try{
    for(const item of plan(group)){
      const page=await browser.newPage({permissions:[],serviceWorkers:'block'});
      try{
        const origin='https://standby.invalid/';
        await page.route('**/*',r=>{
          if(r.request().url()===origin)return r.fulfill({status:200,contentType:'text/html',body:'<!doctype html><body>'});
          result.blocked++;return r.abort();
        });
        await page.goto(origin);
        for(const content of sources)await page.addScriptTag({content});
        await page.evaluate(start);
        const row=await page.evaluate(run,item);
        row.issues=assess(item,row);
        result.rows.push(row);
        await page.evaluate(()=>window.stopProbe());
      }finally{await page.close();}
    }
    return result;
  }finally{await browser.close();}
}
async function report(groups,sources){
  for(const group of groups){
    const data=await exercise(group,sources);
    console.log(JSON.stringify(data));
    if(data.blocked||data.rows.some(r=>r.issues.length)){process.exitCode=2;break;}
  }
}
module.exports={assets,plan,run,assess,exercise,report};
if(require.main===module)report([process.argv[2]],assets()).catch(e=>{console.error(e);process.exitCode=1;});
