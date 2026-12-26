'use strict';
// No device access. The worklet reads silence and two nonmusical amplitude
// markers. A synchronous counter replaces the socket. No packet is retained.
const {modules}=require('./rtc_input_loopback.cjs');
const {start}=require('./rtc_snapshot_loopback.cjs');
function plan(kind){
  if(kind==='pilot')return [['A',20,'normal'],['B',20,'normal'],['B',100,'early']];
  if(kind==='limits')return [
    ...[20,40,100].map(ms=>['B',ms,'early']),
    ...['owner','session','track','backlog','identity','no-prior','stale'].map(s=>['B',20,s])
  ];
  if(kind==='main')return [20,40,100].flatMap(ms=>[...(ms===40?'BAAB':'ABBA')].map(a=>[a,ms,'normal']));
  throw Error('unknown group');
}
async function run([arm,ms,scenario]){
  const wait=ms=>new Promise(r=>setTimeout(r,ms));
  const later=async t=>{while(performance.now()<t)await wait(Math.max(1,t-performance.now()));};
  const q=window.qwenDemo,{pc,ws}=q,video=document.querySelector('#avatar');
  const ac=new AudioContext(),level=ac.createConstantSource(),dest=ac.createMediaStreamDestination();
  level.offset.value=0;level.connect(dest);level.start();
  await ac.resume();
  Object.assign(q,{session:'trial',avatarId:'first',wantMic:true});
  ws.bufferedAmount=0;
  const capture=new AvatarCaptureSession();
  const initial=trialFrames.length;
  let valid=true,gate,last=null,current=null,begin=null,cut=null,reads=0,invalid=0,pre=0;
  const count=()=>({total:0,passed:0});
  const masked=count(),first=count(),second=count(),withdrawn=count();
  let firstAt=null,firstLevelAt=null,lastAt=null,lastRead=null,age=null,duplicates=0,wrong=0,gaps=0;
  try{
    await capture.start({owner:ws,connected:()=>q.pc===pc&&q.ws===ws&&ws.readyState===1,
      acquire:async()=>dest.stream,prepare:mic=>capture.openGraph(mic,ms),ended:()=>{valid=false;}});
    const mic=q.mic=capture.current;
    gate=AvatarStandbyInput.guard(AvatarMediaGrace,pc,q,video,()=>valid);
    capture.listen(mic,{listening:()=>q.listening&&q.mic===mic,
      ready:()=>q.ready||(arm==='B'?gate.packet(current.db,current.at):gate.allowed()),
      floor:()=>-40,volume:()=>{},latency:{input(){}},send:pcm=>{
        if(!current||current.pcm!==pcm||pcm.byteLength!==ms*32){wrong++;return;}
        if(current.sent)duplicates++;
        current.sent=true;
      }});
    const handler=mic.worklet.port.onmessage;
    mic.worklet.port.onmessage=e=>{
      const {pcm,db,at}=e.data;
      const seen=performance.now();
      current={pcm,db,at,sent:false};
      try{
        handler(e);
        if(begin===null){pre++;return;}
        const t=Math.round(seen-begin);
        const mark=db> -60;
        if(mark)firstLevelAt??=t;
        const incr=counter=>{counter.total++;if(current.sent)counter.passed++;};
        incr(masked);
        if(mark)incr(t<1400?first:second);
        if(cut!==null)incr(withdrawn);
        if(current.sent){
          firstAt??=t;
          if(lastAt!==null&&Math.abs(at-lastAt-ms)>.5)gaps++;
          lastAt=at;age=lastRead===null?null:Math.ceil(seen-lastRead);
        }
      }finally{last={db,at,seen};current=null;}
    };
    const poll=async()=>{
      const apply=gate.begin();
      const stats=await pc.getStats();
      reads++;
      let view=stats;
      if(scenario==='identity'&&cut!==null){
        view=new Map(stats);
        for(const [key,row]of view)if(row.type==='inbound-rtp'&&row.kind==='audio')
          view.set(key,{...row,ssrc:row.ssrc+1});
      }
      if(!apply||!apply(view))invalid++;else lastRead=performance.now();
    };
    await wait(380);
    if(scenario!=='no-prior')await poll();
    await wait(40);
    const ready=!!(last&&pre&&pc.connectionState==='connected'&&!invalid);
    const mask=state=>Object.defineProperty(pc,'connectionState',{configurable:true,value:state});
    mask('disconnected');q.ready=false;begin=performance.now();
    const armed=arm==='B'?gate.defer(ms,last):gate.change();
    const zero=ac.currentTime;
    for(const [t,amplitude]of [[scenario==='early' ? .025 : .68,.2],[1.12,0],[1.62,-.2],[2.05,0]])
      level.offset.setValueAtTime(amplitude,zero+t);
    for(const t of [240,640,960,1040,1440,1800,1840,2240]){
      await later(begin+t);
      if(t===960){
        if(['normal','early','no-prior'].includes(scenario))continue;
        cut=Math.round(performance.now()-begin);
        if(scenario==='owner')valid=false;
        if(scenario==='session')q.session='next';
        if(scenario==='track')dest.stream.getAudioTracks()[0].enabled=false;
        if(scenario==='backlog')ws.bufferedAmount=1;
      }else if(t===1800){mask('connecting');gate.change();}
      else if(cut===null||scenario!=='stale')await poll();
    }
    await later(begin+2400);
    const elapsed=Math.round(performance.now()-begin);
    return {arm,ms,scenario,pre,ready,armed,reads,invalid,masked,first,second,withdrawn,firstAt,
      firstLevelAt,age,elapsed,cut,duplicates,wrong,gaps,frames:trialFrames.length-initial,
      actual:Reflect.get(RTCPeerConnection.prototype,'connectionState',pc)==='connected'};
  }finally{
    gate?.stop();capture.stop();delete pc.connectionState;
    level.stop();dest.stream.getTracks().forEach(t=>t.stop());await ac.close();
  }
}
function evaluate([arm,ms,scenario],row){
  const issues=[];
  const {first,second,masked,withdrawn}=row;
  if(row.arm!==arm||row.ms!==ms||row.scenario!==scenario||!row.ready||!row.actual||
     !row.pre||row.frames<32||row.duplicates||row.wrong||row.gaps||
     Math.abs(row.elapsed-2400)>150||Math.abs(ms*masked.total-row.elapsed)>ms+120)issues.push('capture');
  if(row.armed!==(arm==='B'&&scenario!=='no-prior'))issues.push('entry');
  if(first.total===0||(!second.total&&scenario!=='track'))issues.push('markers');
  if(arm==='A'||scenario==='early'||scenario==='no-prior'){
    if(masked.passed||row.firstAt!==null)issues.push('unexpected grant');
    if(scenario==='early'&&!(row.firstLevelAt<230))issues.push('late marker');
  }else{
    if(!(row.firstAt>=225&&row.firstAt<=525&&row.firstAt<row.firstLevelAt&&first.passed))issues.push('admission');
    if(scenario==='normal'){
      if(row.invalid||first.passed!==first.total||second.passed!==second.total||
         masked.passed*ms<1800||row.reads!==7)issues.push('incomplete markers');
    }else{
      if(!withdrawn.total||second.passed||!(row.cut>=940&&row.cut<1050))issues.push('withdrawal');
      if(scenario==='stale'||scenario==='identity'){
        if(!(row.age>=0&&row.age<=621))issues.push('old read');
      }else if(withdrawn.passed)issues.push('continued');
    }
  }
  return issues;
}
async function exercise(kind,sources){
  const {chromium}=require('playwright');
  const browser=await chromium.launch({channel:'msedge',headless:true,
    args:['--disable-background-networking','--no-first-run','--mute-audio','--autoplay-policy=no-user-gesture-required']});
  const result={kind,version:browser.version(),blocked:0,rows:[]};
  try{
    for(const item of plan(kind)){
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
        row.issues=evaluate(item,row);
        result.rows.push(row);
        await page.evaluate(()=>window.stopProbe());
      }finally{await page.close();}
    }
    return result;
  }finally{await browser.close();}
}
async function report(groups,sources){
  for(const group of groups){
    const result=await exercise(group,sources);
    console.log(JSON.stringify(result));
    if(result.blocked||result.rows.some(r=>r.issues.length)){process.exitCode=2;break;}
  }
}
module.exports={plan,run,evaluate,exercise,report,modules};
if(require.main===module)report([process.argv[2]],modules()).catch(e=>{console.error(e);process.exitCode=1;});
