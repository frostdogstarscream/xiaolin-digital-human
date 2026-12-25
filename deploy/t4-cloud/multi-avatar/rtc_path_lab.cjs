'use strict';
// Real media and WebSocket signaling, all on loopback. No site or operator session.
const {validate,drive}=require('./rtc_route_lab.cjs');
const path=require('node:path');
const fs=require('node:fs');
const readline=require('node:readline');
const emit=reply=>process.stdout.write(JSON.stringify(reply)+'\n');

function check(m){
  if(m.action==='start'){
    const url=new URL(m.url);
    if(!['A','B'].includes(m.arm)||m.url!==url.href||url.protocol!=='ws:'||
      url.hostname!=='127.0.0.1'||Number(url.port)<1024||
      url.username||url.password||m.url!==url.origin+url.pathname||!/^\/[0-9a-f]{32}$/.test(url.pathname))
      throw Error('loopback');
  }else if(m.action==='probe'){
    validate({...m,udp:m.proofUdp});
  }
  validate(m);
}

async function start(m){
  const ws=window.localSignal=new WebSocket(m.url);
  await new Promise((resolve,reject)=>{
    ws.onopen=resolve;ws.onerror=reject;setTimeout(reject,3500);
  });
  window.testArm=m.arm;
  window.seed=true;
  window.checked=window.AvatarPathProof.client(data=>ws.send(JSON.stringify(data)),result=>{
    window.trace.checks.push(result);
  });
  ws.onmessage=({data})=>{
    const e=JSON.parse(data);
    if(e.type!=='route_answer')throw Error('wrong reply');
    if(window.interrupt)window.voice.userSpeaking=true;
    window.checked.answer(e);
  };
}

async function probe(m){
  const {AvatarTransport:api,pc,controller}=window;
  const started=performance.now(),initial=window.mark.frames;
  window.time+=m.advance;
  window.interrupt=m.interrupt;
  window.voice={wakeState:'waiting'};
  const eligible=()=>window.pc===pc&&pc.connectionState==='connected'&&!document.hidden&&
      api.idle(window.voice);
  const trace=window.trace={at:window.time,direct:null,udp:null,vote:null,checks:[]};
  const ice=m.stun===null?[]:[{urls:'stun:127.0.0.1:'+m.stun}];
  const config={iceServers:ice.concat(m.udp)};
  const direct=async()=>trace.direct=await api.probeUdp(config);
  const relay=async()=>trace.udp=await api.probeUdpRelay(config);
  const upgrade=tier=>{trace.vote=window.promoted=tier;};
  if(window.testArm==='A'){
    await controller.check(pc,window.time,eligible,direct,upgrade,relay);
  }else{
    // Keep allocation-only and bidirectional counters separate.
    await window.AvatarPathProof.check(controller,pc,window.time,eligible,
      {...api,probeUdp:direct,probeUdpRelay:relay},{iceServers:ice.concat(m.proofUdp)},upgrade,window.checked);
  }
  return {...trace,speech:!!window.voice.userSpeaking,spent:Math.round(performance.now()-started),
    live:window.pc===pc&&pc.connectionState==='connected',frames:window.mark.frames-initial};
}

async function observe(page,browser,event,status){
  try{return await page.evaluate(drive,event)}
  catch{
    // Page closures and failed evaluate calls are not a missing RTP stream.
    const code=status.crash?'crash':!browser.isConnected()?'disconnected':
      page.isClosed()?'closed':'evaluate';
    return {error:'sample',code};
  }
}

async function main(drivers={start,probe}){
  const {chromium}=require('playwright');
  const lines=readline.createInterface({input:process.stdin,crlfDelay:Infinity});
  const input=lines[Symbol.asyncIterator]();
  const browser=await chromium.launch({channel:'msedge',headless:true,args:[
    '--allow-loopback-in-peer-connection','--disable-background-networking','--no-first-run',
    '--mute-audio','--autoplay-policy=no-user-gesture-required']});
  try{
    const page=await browser.newPage({viewport:{width:1080,height:1920}});
    let scriptErrors=0,external=0,sockets=0;
    const status={crash:false};
    page.on('crash',()=>{status.crash=true});
    page.on('pageerror',()=>scriptErrors++);
    page.on('websocket',()=>sockets++);
    await page.route('**/*',r=>{external++;return r.abort();});
    await page.setContent('<!doctype html><style>body{margin:0}</style><video muted autoplay playsinline></video>');
    for(const name of ['rtc_transport.js','rtc_path_proof.js']){
      const local=path.join(__dirname,name);
      await page.addScriptTag({path:fs.existsSync(local)?local:
        path.join(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2',name)});
    }
    for await(const line of input){
      const m=JSON.parse(line);
      check(m);
      drivers.validate?.(m);
      if(m.action==='read'){
        const observation=await observe(page,browser,m,status);
        emit(observation);
        if(observation.error){process.exitCode=1;return}
        continue;
      }
      if(m.action==='start'){
        await page.evaluate(drivers.start,m);
      }else if(m.action==='choose'){
        await page.evaluate(({udp,tcp})=>{
          if(!window.seed)return;
          window.seed=false;
          // Both arms start from the same connected TCP state. Setup outages
          // were already exercised with real peers in the separate route test.
          const config={iceServers:[udp,tcp]};
          window.controller.choose(config,0,false,'');
          window.controller.choose(config,1,false,'');
        },m);
      }else if(m.action==='probe'){
        emit(await page.evaluate(drivers.probe,m));
        continue;
      }else if(m.action==='quit'){
        const released=await page.evaluate(async()=>{
          window.checked.close();
          const ws=window.localSignal;
          if(ws.readyState!==WebSocket.OPEN)return false;
          return new Promise(resolve=>{
            ws.onclose=event=>resolve(event.wasClean&&!window.pc);
            ws.close(1000);setTimeout(()=>resolve(false),2000);
          });
        });
        emit({scriptErrors,external,sockets,browser:browser.version(),released});
        return;
      }
      emit(await page.evaluate(drive,m));
    }
  }finally{lines.close();await browser.close();}
}
if(require.main===module)main().catch(()=>{emit({error:'path_lab'});process.exitCode=1;});
module.exports={check,main,observe};
