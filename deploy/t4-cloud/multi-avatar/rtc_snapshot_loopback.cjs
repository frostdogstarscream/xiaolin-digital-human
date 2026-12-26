'use strict';
const assert=require("node:assert/strict");
const {causes,loadSnapshot}=require('./rtc_snapshot_diagnostics.cjs');
const snapshot=loadSnapshot();
async function start(){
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
    a.addTrack(m.stream.getAudioTracks()[0],stream);
    await a.setLocalDescription(await a.createOffer());
    await pc.setRemoteDescription(a.localDescription);
    await pc.setLocalDescription(await pc.createAnswer());
    await a.setRemoteDescription(pc.localDescription);
    await wait(async()=>pc.connectionState==='connected' && video.videoWidth===160 &&
      [...(await pc.getStats()).values()].some(v=>v.type==='inbound-rtp' && v.framesDecoded>4));
    return {pc,video};
  }
  const context=new AudioContext({sampleRate:48000});
  await context.resume();
  const silence=context.createConstantSource(),m=context.createMediaStreamDestination();
  silence.offset.value=0;
  silence.connect(m);silence.start();
  const {pc,video}=await source();
  video.id='avatar';
  window.qwenDemo={pc,ready:true,listening:true,wakeState:'waiting',mic:{},ws:{readyState:1}};
  window.standbyCounters={mic:1,model:0,text:0,failures:0};
  window.trialFrames=[];window.trialFrameOverflow=0;window.trialEvents=[];
  function update(_,m){window.trialFrames.push([m.presentedFrames]);video.requestVideoFrameCallback(update);}
  video.requestVideoFrameCallback(update);
  window.stopProbe=async()=>{for(const close of clean)close();silence.stop();m.stream.getTracks().forEach(t=>t.stop());await context.close();};
  await wait(()=>window.trialFrames.length>5);
}

module.exports={start};
if(require.main===module)(async()=>{
  const {chromium}=require("playwright");
  const browser=await chromium.launch({channel:'msedge',headless:true,args:['--disable-background-networking','--no-first-run','--mute-audio','--autoplay-policy=no-user-gesture-required']});
  try{
    const page=await browser.newPage();
    await page.route('**/*',r=>r.abort());
    await page.evaluate(start);
    const records=[];
    try{
      for(const label of ['plain','peer','dtls','pair','no_local','multi','finish']){
        await page.evaluate(label=>{
          const q=window.qwenDemo;
          if(!window.nativePc)window.nativePc=q.pc;
          const real=window.nativePc;
          window.reads=0;
          q.pc={
            getConfiguration:()=>real.getConfiguration(),
            get connectionState(){return label==='peer'?'disconnected':real.connectionState;},
            get iceConnectionState(){return real.iceConnectionState;},
            async getStats(){
              ++window.reads;
              const report=new Map(await real.getStats());
              const tx=[...report.values()].find(v=>v.type==='transport'&&v.selectedCandidatePairId);
              const pair=report.get(tx.selectedCandidatePairId);
              // Only substitute a copied snapshot value. No transport control.
              if(label==='dtls')report.set(tx.id,{...tx,dtlsState:'closed'});
              if(label==='pair')report.set(pair.id,{...pair,state:'in-progress'});
              if(label==='multi')report.set(pair.id,{...pair,nominated:false,bytesSent:0});
              if(label==='no_local')report.delete(pair.localCandidateId);
              return report;
            }
          };
        },label);
        const row=await page.evaluate(snapshot,'fixture.invalid');
        const reads=await page.evaluate(()=>window.reads);
        const bad=causes(row.connection);
        assert.equal(reads,1);
        assert.deepEqual(bad,({plain:[],peer:['peer'],dtls:['dtls'],pair:['pair'],no_local:['local'],multi:['nominated','sent'],finish:[]})[label]);
        assert.equal(row.connected,!bad.length);
        const frames=row.frames.at(-1)[0];
        records.push({label,reads,bad,connected:row.connected,ice:row.connection.ice,frames});
        await page.waitForFunction(n=>window.trialFrames.at(-1)[0]>n,frames);
      }
    }finally{await page.evaluate(()=>window.stopProbe());}
    console.log(JSON.stringify({version:browser.version(),records}));
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
