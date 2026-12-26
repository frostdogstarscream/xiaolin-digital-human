'use strict';
// The page consumes a canvas motion source and generated silence on two local
// peers. No microphone, conversation socket, TURN server or model is used.
const {start}=require('./rtc_snapshot_loopback.cjs');
function assets(){
  const fs=require('node:fs'),path=require('node:path');
  return ['rtc_transport.js','rtc_media_grace.js'].map(name=>fs.readFileSync(
    path.resolve(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2',name),'utf8'
  ).replace(/\r\n/g,'\n'));
}
function plan(reselection=false){
  if(reselection)return [['B','serial'],['B','late-serial'],
    ...[...'ABBA'].map(arm=>[arm,'recovery']),['B','late-serial'],['B','serial']];
  return [['B','short'],['B','initial-loss'],['B','late-loss'],['B','timeout'],
    ['B','input'],['B','role'],['B','control'],['B','hard-cap'],
    ...[...'ABBA'].map(arm=>[arm,'recovery']),
    ...['ssrc','clock','late-ssrc','late-clock'].map(name=>['B',name])];
}
async function run([arm,scenario]){
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const q=window.qwenDemo,pc=q.pc,video=document.getElementById('avatar');
  const real=Object.getOwnPropertyDescriptor(RTCPeerConnection.prototype,'connectionState').get;
  const read=pc.getStats.bind(pc);
  const state=()=>real.call(pc);
  Object.assign(q,{session:'fiction',provider:false,micDb:-100,avatarId:'a'});
  q.ws.bufferedAmount=0;
  const {ws}=q;
  const valid=()=>q.ws===ws&&q.pc===pc;
  const same=()=>{const {session,avatarId}=q;return ()=>valid()&&q.session===session&&q.avatarId===avatarId;};
  let mask=null,reads=0,first=null,action=null,touched=0;
  const events=[];
  const at=()=>Math.round(performance.now()-t);
  const expire=()=>events.push(at());
  Object.defineProperty(pc,'connectionState',{configurable:true,get:()=>mask||state()});
  pc.getStats=()=>{
    reads++;first??=at();
    if(action!==null&&scenario==='timeout')return new Promise(()=>{});
    // Leave the real connection and browser statistics untouched. Change
    // one field in a local snapshot, never data returned by the browser.
    const late=scenario.startsWith('late-');
    const key=late?scenario.slice(5):scenario;
    if(!['ssrc','clock','serial'].includes(key)||(late?action===null:reads<2))return read();
    return read().then(stats=>{
      const view=new Map(stats);
      const kind=(key==='ssrc')!==late?'audio':'video';
      for(const [id,sample]of stats){
        if(key==='serial'){
          if(sample.type==='transport'&&sample.selectedCandidatePairId&&
             Number.isSafeInteger(sample.selectedCandidatePairChanges)){
            view.set(id,{...sample,selectedCandidatePairChanges:sample.selectedCandidatePairChanges+2});
            touched++;
          }
          continue;
        }
        if(sample.type!=='inbound-rtp'||sample.kind!==kind)continue;
        const replacement=key==='ssrc'?{ssrc:(sample.ssrc+1)>>>0}:{timestamp:0};
        view.set(id,{...sample,...replacement});touched++;
      }
      return view;
    });
  };
  const deadline=arm==='B' ? AvatarMediaGrace.bind(AvatarTransport,pc,valid,expire,()=>{},same,q,video,video.srcObject)
                          : AvatarTransport.peerDeadline(pc,valid,expire,()=>{});
  deadline.observe();
  const frames=trialFrames.length;
  const t=performance.now();
  try{
    mask='disconnected';deadline.observe();
    await delay(1700);mask='connecting';deadline.observe();
    if(scenario==='initial-loss'){
      video.srcObject.getAudioTracks()[0].enabled=false;
      action=at();
    }else if(['late-loss','input','role','control','timeout','late-ssrc','late-clock','late-serial'].includes(scenario)){
      await delay(6400-at());action=at();
      if(scenario==='late-loss')video.srcObject.getVideoTracks()[0].stop();
      if(scenario==='input'){q.micDb=-20;deadline.input();}
      if(scenario==='role'){q.avatarId='b';deadline.changeOwner();}
      if(scenario==='control')ws.bufferedAmount=1;
    }
    const duration=scenario==='short'?2200:scenario==='recovery'?10000:scenario==='hard-cap'?11850:7300;
    await delay(Math.max(0,duration-at()));
    mask=null;deadline.observe();
    await delay(200);
    const after=reads;
    deadline.close();
    await delay(440);
    return {arm,scenario,first,reads,events,action,touched,frames:trialFrames.length-frames,live:state()==='connected',
            stray:reads-after,micRequests:window.deviceRequests};
  }finally{deadline.close();delete pc.connectionState;}
}
function evaluate(row){
  const {arm,scenario,first,reads,events,action,frames,live,stray,micRequests}=row;
  const issues=[];
  const probes=arm==='B'&&!['short','initial-loss'].includes(scenario);
  if(!live||stray||micRequests!==0)issues.push('isolation');
  const early=['ssrc','clock','serial'].includes(scenario);
  const fault=early||['late-ssrc','late-clock','late-serial'].includes(scenario);
  if(row.touched!==Number(fault))issues.push('snapshot');
  if(probes ? !(first>=4940&&first<5250&&(early?reads===2:reads>=3&&reads<=17)) : reads!==0)issues.push('probes');
  if(frames<25)issues.push('no motion');
  const at=events[0];
  if(scenario==='short'||(arm==='B'&&scenario==='recovery')){
    if(events.length)issues.push('unexpected reconnect');
  }else{
    if(events.length!==1)issues.push('retry count');
    if(arm==='A'||scenario==='initial-loss'||early){
      if(!(at>=5990&&at<=6200))issues.push('deadline');
    }else if(scenario==='hard-cap'){
      if(!(at>=11490&&at<=11700))issues.push('limit');
    }else if(!(action>=6300&&at>=action&&at-action<=650))issues.push('revocation');
  }
  return issues;
}
async function exercise(sources,reselection=false){
  const {chromium}=require('playwright');
  const browser=await chromium.launch({channel:'msedge',headless:true,
    args:['--disable-background-networking','--no-first-run','--mute-audio','--autoplay-policy=no-user-gesture-required']});
  let requests=0;
  const rows=[];
  try{
    for(const item of plan(reselection)){
      const page=await browser.newPage();
      try{
        await page.route('**/*',r=>{requests++;return r.abort();});
        await page.evaluate(()=>{
          window.deviceRequests=0;
          if(navigator.mediaDevices)navigator.mediaDevices.getUserMedia=()=>{
            window.deviceRequests++;
            throw Error('device forbidden');
          };
        });
        for(const content of sources)await page.addScriptTag({content});
        await page.evaluate(start);
        const row=await page.evaluate(run,item);
        row.issues=evaluate(row);
        rows.push(row);
        await page.evaluate(()=>window.stopProbe());
      }finally{await page.close();}
    }
    return {version:browser.version(),requests,rows};
  }finally{await browser.close();}
}
async function report(sources,reselection=false){
  const r=await exercise(sources,reselection);
  console.log(JSON.stringify(r));
  if(r.requests||r.rows.some(v=>v.issues.length))process.exitCode=2;
}
module.exports={assets,plan,run,evaluate,exercise,report};
if(require.main===module)report(assets()).catch(e=>{console.error(e);process.exitCode=1;});
