'use strict';
// Playwright can evaluate this in an isolated document with rtc_transport.js
// and performance_monitor.js loaded. No signaling or microphone is used.
async function exercise() {
  const schedule=window.setInterval, cancel=window.clearInterval;
  const modes=['role','back','session','socket','peer','refresh'];
  let tick,trials=0,reads=0,rows=0,reconnects=0,frames=0,unexpected=0;
  const check=ok=>{if(!ok)unexpected++;};
  window.setInterval=(fn,ms)=>{check(ms===1000);tick=fn;return 7;};
  window.clearInterval=id=>{check(id===7);tick=null;};
  try{
    for(const mode of modes)for(const timeout of [false,true])for(const cooldown of [false,true]){
      let generation=0,n=0,complete,held=false,frame,scheduled=0;
      const values=[],retries=[];
      const report=()=>new Map([['v',{id:'v',type:'inbound-rtp',kind:'video',ssrc:15,
        timestamp:1000*++n,framesReceived:n*50,framesDecoded:50,packetsReceived:n*180}]]);
      function bind(){
        const pc={connectionState:'connected',getStats(){
          reads++;
          return held?new Promise(resolve=>complete=resolve):report();
        }};
        if(timeout)AvatarPerformance.protectStats(pc);
        if(cooldown)AvatarPerformance.protectStall(pc);
        return pc;
      }
      const socket=()=>({readyState:1,bufferedAmount:0,send(raw){
        const row=JSON.parse(raw).metrics;
        check(!Object.keys(row).some(k=>/session|avatar|generation/i.test(k)));
        values.push(row);
      }});
      const demo={pc:bind(),ws:socket(),checkRoute(){},avatarId:'amber',session:'one'};
      const owner=()=>{const id=generation;return ()=>id===generation;};
      const video={requestVideoFrameCallback(fn){frame=fn;return ++scheduled;},cancelVideoFrameCallback(){}};
      const label=document.createElement('span');
      const stop=AvatarPerformance.watch(demo,video,label,()=>retries.push(n),owner);
      try{
        for(let i=0;i<5;i++)await tick();
        check(values.length===4&&retries.length===0);
        held=true;
        const pending=tick(),old=frame;
        if(mode==='role')demo.avatarId='blue';
        if(mode==='back'){demo.avatarId='blue';generation++;demo.avatarId='amber';generation++;}
        if(mode==='session')demo.session='two';
        if(mode==='socket')demo.ws=socket();
        if(mode==='peer')demo.pc=bind();
        if(mode==='refresh')demo.avatarId='amber';
        old(0,{presentedFrames:35,presentationTime:70});
        frames++;
        check(scheduled===(mode==='refresh'?2:1));
        complete(report());await pending;
        check(values.length===(mode==='refresh'?5:4));
        check(retries.length===(mode==='refresh'?1:0));
        held=false;
        if(mode!=='refresh'){
          for(let i=0;i<5;i++)await tick();
          check(values.length===8&&retries.length===0);
          await tick();
          check(values.length===9&&retries.length===1);
        }
        rows+=values.length;reconnects+=retries.length;trials++;
      }finally{stop();}
      check(!tick&&!label.textContent);
    }
  }finally{window.setInterval=schedule;window.clearInterval=cancel;}
  return {trials,reads,frames,rows,reconnects,unexpected};
}


// Hold the next real stats report on one live connection. Compare both
// monitors against the same frames, socket, track and switch event.
async function samePeer({pc,video},wait,delay,clean,scenario){
  const raw=pc.getStats.bind(pc),held=[],pairs=[];
  for(const api of [window.before,window.after]){
    const data={base:0,during:0,late:0,retries:0,checks:0,leaks:0};
    let phase='base',generation=0;
    const demo={pc,avatarId:'amber',session:'first',checkRoute(){if(phase==='late')data.checks++;},
      ws:{readyState:1,bufferedAmount:0,send(text){
        const row=JSON.parse(text).metrics;
        data[phase]++;
        if(!Number.isSafeInteger(row.framesDecoded)||row.framesDecoded<=0||
          Object.keys(row).some(k=>/session|avatar|generation/i.test(k)))data.leaks++;
      }}};
    const owner=()=>{const n=generation;return ()=>n===generation;};
    const stop=api.watch(demo,video,{},()=>data.retries++,owner);
    clean.push(stop);
    pairs.push({data,set(value){phase=value;},switchOwner(){
      if(scenario==='session')demo.session='second';
      if(scenario==='role'||scenario==='reject')demo.avatarId='blue';
      if(scenario==='back'){demo.avatarId='blue';generation++;demo.avatarId='amber';generation++;}
      phase='during';
    }});
  }
  await wait(()=>pairs.every(r=>r.data.base>0));
  pc.getStats=()=>new Promise((resolve,reject)=>held.push({resolve,reject,snapshot:raw()}));
  await wait(()=>held.length===2);
  pc.getStats=raw;
  const captured=await Promise.all(held.map(h=>h.snapshot));
  for(const p of pairs)p.switchOwner();
  await delay(2420);
  for(const p of pairs)p.set('late');
  held.forEach((h,i)=>scenario==='reject'?h.reject(Error('discard')):h.resolve(captured[i]));
  // Drain the held results within the same event-loop task, before any
  // new timer callback can produce another sample.
  await Promise.resolve();await Promise.resolve();
  return pairs.map(p=>({...p.data}));
}

async function compare(browser,sources,loopback){
  const page=await browser.newPage();
  const errors=[];
  try{
    page.on('pageerror',e=>errors.push(e.name));
    await page.route('**/*',route=>route.abort());
    for(const key of ['transport','before','after']){
      await page.addScriptTag({content:sources[key]});
      if(key!=='transport')await page.evaluate(key=>{window[key]=window.AvatarPerformance;},key);
    }
    const simulated=await page.evaluate(exercise);
    await page.addScriptTag({content:'window.ownerProbe='+samePeer.toString()});
    const real=[];
    for(const scenario of ['role','session','back','reject','refresh']){
      const pair=await page.evaluate(loopback,{scenario});
      real.push({scenario,pair});
    }
    return {version:browser.version(),simulated,real,errors};
  }finally{await page.close();}
}

function verify(result){
  const {simulated,real,errors}=result;
  if(errors.length||simulated.trials!==24||simulated.reads!==264||simulated.frames!==24||
     simulated.rows!==200||simulated.reconnects!==24||simulated.unexpected!==0)
    throw Error('Synthetic monitor or page error');
  if(real.map(x=>x.scenario).join()!=='role,session,back,reject,refresh')throw Error('Missing case');
  for(const {scenario,pair} of real){
    if(pair.length!==2)throw Error('Missing monitor');
    const [a,b]=pair;
    for(const x of pair){
      if(x.base<1||x.retries!==0||x.leaks!==0||x.checks!==x.late)throw Error('Unexpected feedback');
    }
    if(a.during!==0||a.late!==+(scenario!=='reject')||
        b.late!==+(scenario==='refresh')||(scenario==='refresh'?b.during!==0:b.during<1))
      throw Error('Stale or missing data: '+scenario);
  }
}

module.exports={exercise,samePeer,compare,verify};

if(require.main===module)(async()=>{
  const fs=require('node:fs'),path=require('node:path'),{chromium}=require('playwright');
  const directory=path.resolve(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2');
  const load=name=>fs.readFileSync(path.resolve(directory,name),'utf8');
  if(process.argv.length!==3)throw Error('Supply the pre-change monitor path');
  const sources={transport:load('rtc_transport.js'),before:load(path.resolve(process.argv[2])),
                 after:load('performance_monitor.js')};
  const browser=await chromium.launch({channel:'msedge',headless:true,
    args:['--disable-background-networking','--no-first-run','--mute-audio']});
  try{
    const result=await compare(browser,sources,require('./rtc_poll_ownership.cjs').exercise);
    console.log(JSON.stringify(result));
    verify(result);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
