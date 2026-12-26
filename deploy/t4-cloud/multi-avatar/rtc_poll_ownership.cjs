'use strict';
// Run in an isolated blank browser page. Synthetic colour bars, no voice or ICE servers.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require('playwright');

async function exercise(disposition){
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function wait(predicate,limit=7000){
    const end=performance.now()+limit;
    do{
      if(await predicate())return;
      await delay(40);
    }while(performance.now()<end);
    throw Error('Loopback evidence timeout');
  }
  const clean=[];
  async function source(){
    const canvas=document.createElement('canvas');
    canvas.width=160;canvas.height=96;
    const c=canvas.getContext('2d');
    let n=0;
    const paint=setInterval(()=>{
      c.fillStyle='#164798';c.fillRect(0,0,160,96);
      c.fillStyle='#ebc364';c.fillRect((++n*4)%160,0,18,96);
    },32);
    const stream=canvas.captureStream(30);
    const a=new RTCPeerConnection({iceServers:[]}),pc=new RTCPeerConnection({iceServers:[]});
    const video=document.createElement('video');
    video.muted=true;video.autoplay=true;video.playsInline=true;
    document.body.append(video);
    clean.push(()=>{
      clearInterval(paint);a.close();pc.close();
      video.srcObject=null;video.remove();for(const t of stream.getTracks())t.stop();
    });
    a.onicecandidate=e=>{if(e.candidate)pc.addIceCandidate(e.candidate);};
    pc.onicecandidate=e=>{if(e.candidate)a.addIceCandidate(e.candidate);};
    pc.ontrack=e=>{video.srcObject=e.streams[0];};
    a.addTrack(stream.getVideoTracks()[0],stream);
    await a.setLocalDescription(await a.createOffer());
    await pc.setRemoteDescription(a.localDescription);
    await pc.setLocalDescription(await pc.createAnswer());
    await a.setRemoteDescription(pc.localDescription);
    await wait(async()=>pc.connectionState==='connected' && video.videoWidth===160 &&
      [...(await pc.getStats()).values()].some(v=>v.type==='inbound-rtp' && v.framesDecoded>4));
    return {pc,video};
  }
  try{
    const old=await source();
    if(disposition?.scenario)return await window.ownerProbe(old,wait,delay,clean,disposition.scenario);
    const fresh=await source();
    const held=[];
    const raw=old.pc.getStats.bind(old.pc);
    const ticket=await raw();
    const rows=[];
    const watchVideo=old.video;
    for(const api of [window.before,window.after]){
      const data={first:[],second:[],routeChecks:0,reconnects:0};
      const channel=k=>({readyState:1,bufferedAmount:0,send:s=>data[k].push(JSON.parse(s).metrics.framesDecoded)});
      const demo={pc:old.pc,ws:channel('first'),checkRoute(){if(this.pc===fresh.pc)data.routeChecks++;}};
      const stop=api.watch(demo,watchVideo,{},()=>data.reconnects++);
      clean.push(stop);
      rows.push({demo,data,channel});
    }
    await wait(()=>rows.every(r=>r.data.first.length>=1));
    old.pc.getStats=()=>new Promise((resolve,reject)=>held.push({resolve,reject}));
    await wait(()=>held.length===2);
    old.pc.close();
    watchVideo.srcObject=fresh.video.srcObject;
    await watchVideo.play();
    for(const r of rows){
      r.demo.pc=fresh.pc;
      r.demo.ws=r.channel('second');
    }
    await delay(3400);
    const heldStats=rows.map(r=>({updates:r.data.second.length,checks:r.data.routeChecks}));
    for(const h of held){
      if(disposition==='resolve')h.resolve(ticket);
      else h.reject(Error('Old peer closed'));
    }
    await wait(()=>rows.every(r=>r.data.second.length>=2));
    return rows.map(({data},i)=>({prior:data.first.length,held:heldStats[i],final:data.second.length,
      checks:data.routeChecks,reconnects:data.reconnects,
      positive:[...data.first,...data.second].every(n=>Number.isSafeInteger(n)&&n>0&&n<120)}));
  }finally{for(const finish of clean.reverse())finish();}
}

async function probe(browser,original,directory){
  const page=await browser.newPage();
  try{
    const errors=[];
    page.on('pageerror',e=>errors.push(e.name));
    await page.route('**/*',r=>r.abort());
    for(const [key,name] of [['transport','rtc_transport.js'],['before',original],['after','performance_monitor.js']]){
      const src=fs.readFileSync(path.resolve(directory,name),'utf8');
      await page.addScriptTag({content:src});
      if(key!=='transport')await page.evaluate(key=>{window[key]=window.AvatarPerformance;},key);
    }
    const results=[];
    for(const disposition of ['reject','resolve']){
      const pair=await page.evaluate(exercise,disposition);
      for(const r of pair){
        assert.equal(r.positive,true);
        assert.equal(r.reconnects,0);
        assert.equal(r.checks,r.final);
        assert.ok(r.prior>=1&&r.final>=2);
      }
      assert.equal(pair[0].held.updates,0);
      assert.equal(pair[0].held.checks,0);
      assert.ok(pair[1].held.updates>=2);
      assert.equal(pair[1].held.checks,pair[1].held.updates);
      results.push({disposition,pair});
    }
    assert.deepEqual(errors,[]);
    return {version:browser.version(),results};
  }finally{await page.close();}
}

module.exports={probe,exercise};
if(require.main===module)(async()=>{
  const directory=path.resolve(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2');
  assert.equal(process.argv.length,3);
  const browser=await chromium.launch({channel:'msedge',headless:true,
    args:['--disable-background-networking','--no-first-run','--mute-audio']});
  try{console.log(JSON.stringify(await probe(browser,path.resolve(process.argv[2]),directory)));}
  finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
