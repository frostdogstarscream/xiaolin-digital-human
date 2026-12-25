'use strict';
// Numeric-only candidate diagnostics. Keep offer/answer, URLs and credentials off disk.
const {validate,drive}=require('./rtc_route_lab.cjs');
const path=require('node:path');
const fs=require('node:fs');
const readline=require('node:readline');
const emit=value=>process.stdout.write(JSON.stringify(value)+'\n');

function check(m){
  if(m.action==='seed'){
    validate({...m,action:'choose'});
    if(!['udp','tcp'].includes(m.kind))throw Error('kind');
  }else validate(m);
}

// Observe the exact controller, offer and candidate collector used by B4.38.
// drive creates its peer synchronously before the first await.
async function gather(m){
  const start=performance.now(),time=()=>Math.round(performance.now()-start);
  const trace={gathering:null,local:null,completed:null,first:null,
    relay:0,host:0,other:0,end:0,errors:[],overflow:0,success:false};
  if(m.classify===true)trace.categories=[];
  const pending=window.playLeg(m);
  const pc=window.pc;
  const stamp=()=>{
    if(pc.localDescription)trace.local??=time();
    if(pc.iceGatheringState==='gathering')trace.gathering??=time();
    if(pc.iceGatheringState==='complete')trace.completed??=time();
  };
  const candidate=({candidate:c})=>{
    if(c===null){trace.end++;return;}
    trace.first??=time();
    if(c.type==='relay')trace.relay++;
    else if(c.type==='host')trace.host++;
    else trace.other++;
  };
  const failed=e=>{
    if(trace.errors.length===12){trace.overflow++;return;}
    trace.errors.push([time(),Number.isSafeInteger(e.errorCode)?e.errorCode:0]);
    // Retain a bounded category, never the potentially identifying error string.
    if(m.classify===true){
      const text=typeof e.errorText==='string'?e.errorText.toLowerCase():'';
      const labels=[['policy',/block|unsafe|denied|forbidden|restricted|prohibit|not allowed/],
        ['address',/incompatible|not compatible|invalid|address family|interface/],
        ['resolution',/lookup|resolv|dns/],['quota',/quota|capacity|limit/],
        ['auth',/credent|auth|nonce/],['timeout',/time.?out|timed out/],
        ['connect',/connect|unreach|socket/],['allocate',/allocat/]];
      trace.categories.push(labels.find(([,pattern])=>pattern.test(text))?.[0]||(text?'other':'absent'));
    }
  };
  let out;
  try{
    if(pc){
      pc.addEventListener('signalingstatechange',stamp);
      pc.addEventListener('icegatheringstatechange',stamp);
      pc.addEventListener('icecandidate',candidate);
      pc.addEventListener('icecandidateerror',failed);
    }
    out=await pending;
    trace.success=true;
    trace.reason='ok';
  }catch(e){
    // Never allow a failed offer into the media negotiation.
    const empty=e?.message==='音视频候选收集超时';
    trace.reason=!pc?'setup':!pc.localDescription?'local':empty?'empty':'collector';
    out={tier:window.controller.tier,relay:false,attempt:m.attempt,planned:null,sdp:''};
  }finally{
    trace.ms=time();
    if(pc){
      stamp();
      trace.lines=(pc.localDescription?.sdp.match(/^a=candidate:/mg)||[]).length;
      trace.allocated=(pc.localDescription?.sdp.match(/^a=candidate:.* typ relay\b/mg)||[]).length;
      pc.removeEventListener('signalingstatechange',stamp);
      pc.removeEventListener('icegatheringstatechange',stamp);
      pc.removeEventListener('icecandidate',candidate);
      pc.removeEventListener('icecandidateerror',failed);
    }
  }
  return {...out,trace};
}

async function main(){
  const {chromium}=require('playwright');
  const lines=readline.createInterface({input:process.stdin,crlfDelay:Infinity});
  const input=lines[Symbol.asyncIterator]();
  const browser=await chromium.launch({channel:'msedge',headless:true,args:[
    '--allow-loopback-in-peer-connection','--disable-background-networking','--no-first-run',
    '--mute-audio','--autoplay-policy=no-user-gesture-required']});
  try{
    const page=await browser.newPage({viewport:{width:1080,height:1920}});
    let scriptErrors=0,external=0;
    page.on('pageerror',()=>scriptErrors++);
    page.on('websocket',()=>external++);
    await page.route('**/*',r=>{external++;return r.abort();});
    await page.setContent('<!doctype html><style>body{margin:0}</style><video muted autoplay playsinline></video>');
    const local=path.join(__dirname,'rtc_transport.js');
    await page.addScriptTag({path:fs.existsSync(local)?local:
        path.join(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2/rtc_transport.js')});
    await page.addScriptTag({content:'window.playLeg='+drive.toString()+';'});
    for await(const line of input){
      const m=JSON.parse(line);
      check(m);
      if(m.action==='quit'){
        emit({scriptErrors,external,browser:browser.version(),released:await page.evaluate(()=>!window.pc)});
        return;
      }
      if(m.action==='seed'){
        // Only replay the tier selection; this series never starts media.
        await page.evaluate(drive,{action:'start'});
        await page.evaluate(({kind,udp,tcp})=>{
          const config={iceServers:[udp,tcp]};
          window.controller.choose(config,0,false,'');
          if(kind==='tcp')window.controller.choose(config,1,false,'');
        },m);
        emit({ok:true});continue;
      }
      if(m.action==='choose'){
        emit(await page.evaluate(gather,m));continue;
      }
      emit(await page.evaluate(drive,m));
    }
  }finally{lines.close();await browser.close();}
}
if(require.main===module)main().catch(()=>{emit({error:'ice_lab'});process.exitCode=1;});
module.exports={gather,check};
