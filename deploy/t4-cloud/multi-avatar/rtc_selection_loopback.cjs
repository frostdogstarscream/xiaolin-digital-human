'use strict';
// Only synthetic silence and video, in an isolated Edge document. The simulated
// changes affect observations, not negotiation or the actual network path.
const {start}=require('./rtc_snapshot_loopback.cjs');

function plan(){
  const jobs=[['normal','A'],['normal','B']];
  for(const [mode,order] of [['pair','ABBA'],['role','BAAB'],['failed','ABBA'],['serial','BAAB']]){
    for(const arm of order)jobs.push([mode,arm]);
  }
  return jobs;
}

async function exercise(mode){
  const demo=window.qwenDemo,pc=demo.pc,video=document.getElementById('avatar');
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const native=pc.getStats.bind(pc);
  const rows=[],label={},targets=[],feedback=[];
  const stream=video.srcObject;
  const receivers=pc.getReceivers();
  const original=window.setInterval;
  const tag='changed-candidate-pair';
  let reads=0,tick,leaks=0,reconnects=0,checks=0,serial=0,old,stable=true;
  const before=trialFrames.length;
  Object.assign(demo,{session:'one',avatarId:'fiction1',micDb:-100,provider:false,checkRoute(){checks++;}});
  demo.ws.bufferedAmount=0;
  demo.ws.send=value=>{
    if(value.includes(tag)||value.includes('fiction')||value.includes('selectedCandidate'))leaks++;
    const {type,metrics:m}=JSON.parse(value);
    if(type!=='media_metrics'||!m)throw Error('unexpected message');
    rows.push({n:reads,ms:m.window_ms,fps:m.decoded_fps,rtt:m.rtt_ms,stalled:m.stall_ms??0});
  };
  for(const r of receivers)AvatarTransport.bindReceiver(pc,r,60,true);
  pc.getStats=async()=>{
    reads++;
    const report=await native();
    const tx=[...report.values()].find(x=>x.type==='transport'&&x.selectedCandidatePairId);
    const pair=report.get(tx.selectedCandidatePairId);
    if(!old)old=pair.id;
    if(old!==pair.id||pair.nominated!==true||tx.dtlsState!=='connected')stable=false;
    if(Number.isSafeInteger(tx.selectedCandidatePairChanges))serial++;
    if(mode==='failed'&&reads===3)throw Error('controlled stats failure');
    const modified=new Map(report);
    const id=mode==='pair'&&reads>=3?tag:pair.id;
    const transport={...tx,selectedCandidatePairId:id};
    if(mode==='serial')transport.selectedCandidatePairChanges=reads<3?1:3;
    modified.delete(pair.id);
    modified.set(tx.id,transport);
    modified.set(id,{...pair,id,currentRoundTripTime:.210});
    return modified;
  };
  let stop;
  try{
    // Only own the monitor clock. The frame producer keeps its native timer.
    window.setInterval=(fn,ms)=>{if(ms!==1000||tick)throw Error('timer');tick=fn;return 0;};
    stop=AvatarPerformance.watch(demo,video,label,()=>{reconnects++;});
    window.setInterval=original;
    const count=mode==='failed'?6:5;
    for(let i=1;i<=count;i++){
      if(i>1)await wait(620);
      if(i===3&&mode==='role')demo.avatarId='fiction2';
      await tick();
      targets.push(receivers.map(r=>r.jitterBufferTarget));
      feedback.push(rows.length);
    }
    return {reads,rows,targets,feedback,checks,reconnects,leaks,serial,stable,
      live:pc.connectionState==='connected'&&video.srcObject===stream,frames:trialFrames.length-before};
  }finally{
    window.setInterval=original;
    stop?.();
  }
}

function assess(mode,arm,row){
  const count=mode==='failed'?6:5;
  const controlled=arm==='B'&&mode!=='normal';
  const elevated=controlled?count:mode==='role'?4:mode==='failed'?5:3;
  const excluded=mode==='failed'?[1,3,4]:controlled||mode==='role'?[1,3]:[1];
  const issues=[];
  if(row.reads!==count||row.frames<40||!row.live||!row.stable||row.reconnects||
     row.leaks||row.checks!==row.rows.length)issues.push('scope');
  if(row.rows.some(r=>!(r.fps>0&&r.ms>=500&&r.ms<=1800&&r.rtt===210)||r.stalled))
    issues.push('media');
  for(let i=1;i<=count;i++){
    const pair=row.targets[i-1],target=i>=elevated?120:60;
    if(pair.length!==2||!pair.every(v=>v===target))issues.push('target'+i);
    if(row.feedback[i-1]!==i-excluded.filter(n=>n<=i).length)issues.push('feedback'+i);
  }
  return issues;
}

async function report(jobs,sources){
  const {chromium}=require('playwright');
  const browser=await chromium.launch({channel:'msedge',headless:true,args:[
    '--disable-background-networking','--no-first-run','--mute-audio','--autoplay-policy=no-user-gesture-required']});
  const result={version:browser.version(),blocked:0,rows:[]};
  try{
    for(const [mode,arm] of jobs){
      const page=await browser.newPage({permissions:[],serviceWorkers:'block'});
      try{
        await page.route('**/*',r=>{result.blocked++;return r.abort();});
        for(const content of sources[arm])await page.addScriptTag({content});
        await page.evaluate(start);
        const row=await page.evaluate(exercise,mode);
        result.rows.push({mode,arm,...row,issues:assess(mode,arm,row)});
        await page.evaluate(()=>window.stopProbe());
      }finally{await page.close();}
    }
  }finally{await browser.close();}
  console.log(JSON.stringify(result));
}
module.exports={start,plan,exercise,assess,report};
