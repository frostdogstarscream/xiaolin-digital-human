// Opt-in, real model usage. Inputs are fixed synthetic 16 kHz mono PCM16 clips.
// No microphone, on-screen text, dialogue content or credentials in test output.
'use strict';
const assert = require('node:assert/strict');
const {readFileSync, lstatSync} = require('node:fs');
const {join} = require('node:path');
const {createHash} = require('node:crypto');
const samples = {
  "wake": "a8214880a1dc51b50856f7cdf7370565b241bc5b511bf9baaf60d293b04483dc",
  "year": "e225caad1e191c604f15eeee6508c549d7dcf116ee9466e8859c1fbb7c624fba",
  "team": "dfb3ce991c1da1ec5363d9a06432ad74f832f0e1f7f770583d884ea80489bcc5",
  "listen": "810d63e4e2e9a9268b16a971a1c661b7eeb6f0c9fb54729a7ca49326d972c716",
  "intro": "97e09567ce9b2792da22fdd961e6c2b6e7c7227a745a7a1879c1bc2d11abaa4b",
  "stop": "3a4bcd6d042f556c44e05fa940e7a752fa14563c8619a41d69a3336dd69761be",
  "pause": "d3dc9f59940c616da5a93d859070442d179e12c53a7fe704e3f3794651115772",
  "bye": "ee3b07d0660f1d704e9c29d5b7a158ecac4592784740c0323df808229ff846fb",
  "ask": "9388f9ac286ec344f0887be9fbd21a1bf81fc8306536fd693abe7f5821d99b28",
  "wakeask": "8db3f5fd92b92dc43ea9a8d0775fee05dffbe773b25543cf75febae64fbe15d3",
  "talk3": "bcd00ee751646eebffba09f9570c7b02261852f25b0707c376c457198ee92983",
  "long": "4e0bf458cad5997848338fdf5ec7bb3794f619029a7eb00577de02dfa95eaa2e",
  "joint": "d52dc2ec5edc1073145ff33f2b019f2f31859d92552f2079e0737945a7e134fe"
};

function prepare(folder,omitted=false){
  const clips={};
  for(const [key,hash] of Object.entries(samples)){
    const path=join(folder, key+'.pcm');
    const info=lstatSync(path);
    assert.ok(info.isFile() && info.size <= 32000*7 && info.size%2===0,key);
    const pcm=readFileSync(path);
    assert.equal(createHash('sha256').update(pcm).digest('hex'),hash,'Unexpected test clip '+key);
    clips[key]=pcm.toString('base64');
  }
  if(omitted){
    // Use the same verified PCM. Remove the opening polite particle at
    // its low-energy boundary. Keep the rest and 130 ms of leading quiet.
    const intro=Buffer.from(clips.intro,'base64');
    clips.intro=Buffer.concat([Buffer.alloc(130*32),intro.subarray(320*32)]).toString('base64');
  }
  return (browser, origin, mode='dialogue')=>{
    assert.ok(['basic','ordinary','edge','direct','dialogue','phrases','stops','relay','relay_tcp','busy',
      'soak','idle','standby','extended','long','onset','reconnect',
      'gap400','gap600','gap800','gap1000','gap1200'].includes(mode),'Unknown trial mode');
    if(mode==='onset'){
      const modified={...clips};
      for(const name of ['year','team','listen']){
        const pcm=Buffer.from(clips[name],'base64');
        let start=0,end=pcm.length-2;
        while(start<end&&Math.abs(pcm.readInt16LE(start))<500)start+=2;
        while(end>start&&Math.abs(pcm.readInt16LE(end))<500)end-=2;
        for(let i=0;i<pcm.length;i+=2){
          if(i<start+32*180||i>end-32*200)pcm.writeInt16LE(Math.round(pcm.readInt16LE(i)/4),i);
        }
        modified[name]=pcm.toString('base64');
      }
      return exercise(browser,origin,modified,mode);
    }
    const pause=Number(/^gap(400|600|800|1000|1200)$/.exec(mode)?.[1]);
    if(!pause)return exercise(browser,origin,clips,mode);
    // Keep every original sample. Insert quiet at a low-energy internal boundary.
    const modified={...clips};
    for(const name of ['year','team','listen']){
      const pcm=Buffer.from(clips[name],'base64');
      let best=Infinity,at=0;
      for(let i=2*Math.floor(.36*pcm.length/2);i<.59*pcm.length;i+=320){
        let energy=0;
        for(let j=i;j<i+640;j+=2)energy+=pcm.readInt16LE(j)**2;
        if(energy<best){best=energy;at=i+320;}
      }
      modified[name]=Buffer.concat([pcm.subarray(0,at),Buffer.alloc(pause*32),pcm.subarray(at)]).toString('base64');
    }
    return exercise(browser,origin,modified,mode);
  };
}

function syntheticMic(){
  navigator.mediaDevices.getUserMedia=async ()=>{
    const context=new AudioContext(), dst=context.createMediaStreamDestination();
    await context.resume();
    window.playClip=base=>{
      const bytes=Uint8Array.from(atob(base),x=>x.charCodeAt(0));
      const pcm=new Int16Array(bytes.buffer);
      const buffer=context.createBuffer(1,pcm.length,16000);
      buffer.copyToChannel(Float32Array.from(pcm,x=>x/32768),0);
      const source=context.createBufferSource();
      source.buffer=buffer;
      source.connect(dst);
      source.start();
    };
    return dst.stream;
  };
}

async function videoStats(){
  const stats=await qwenDemo.pc.getStats();
  const values=[...stats.values()];
  const v=values.find(x=>x.type==='inbound-rtp' && x.kind==='video');
  const selected=values.find(x=>x.type==='transport' && x.selectedCandidatePairId);
  const pair=stats.get(selected?.selectedCandidatePairId);
  const local=stats.get(pair?.localCandidateId);
  const remote=stats.get(pair?.remoteCandidateId);
  const a=values.find(x=>x.type==='inbound-rtp' && x.kind==='audio');
  return {at:performance.now(),peerAddress:remote?.address,
    presented:probe.presentation,submitted:probe.submitted,
    nack:v?.nackCount,pli:v?.pliCount,keys:v?.keyFramesDecoded,
    peerPort:remote?.port,remoteType:remote?.candidateType,
    width:v?.frameWidth,height:v?.frameHeight,audioLost:a?.packetsLost,concealed:a?.concealedSamples,
    audioBytes:a?.bytesReceived,videoBytes:v?.bytesReceived,
    type:local?.candidateType,protocol:local?.protocol,
    relay:local?.relayProtocol,decoded:v?.framesDecoded,freezes:v?.freezeCount,
    freezeMs:Math.round(v?.totalFreezesDuration*1000),lost:v?.packetsLost,dropped:v?.framesDropped};
}

async function checkBusy(browser,origin){
  const other=await browser.newPage();
  try{
    await other.addInitScript(syntheticMic);
    await other.goto(origin+'/',{waitUntil:'domcontentloaded'});
    await other.waitForFunction(()=>document.querySelector('#rtc')?.innerText.includes('请关闭其他')
      && !qwenDemo.ready && !qwenDemo.mic,null,{timeout:8000});
  }finally{await other.close();}
}

async function exercise(browser,origin,clips,mode='dialogue'){
  assert.ok(['http://127.0.0.1:18778','https://127.0.0.1:6445'].includes(origin));
  const page=await browser.newPage({viewport:{width:1070,height:800},deviceScaleFactor:1.2});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.name));
  const wait=ms=>new Promise(r=>setTimeout(r,ms));
  try{
    await page.addInitScript(syntheticMic);
    if(mode==='relay_tcp'){
      // Exercise the original TCP-only fallback without rewriting any TURN credentials.
      await page.addInitScript(()=>{
        const Peer=window.RTCPeerConnection;
        window.RTCPeerConnection=class extends Peer {
          constructor(config){
            const iceServers=(config.iceServers||[]).flatMap(s=>{
              const urls=[].concat(s.urls).filter(u=>/^turns?:/i.test(u)&&/[?&]transport=tcp(?:&|$)/i.test(u));
              return urls.length?[{...s,urls}]:[];
            });
            if(!iceServers.length)throw Error('No TCP relay configured');
            super({...config,iceServers,iceTransportPolicy:'relay'});
          }
        };
      });
    }
    await page.goto(origin+(mode==='relay'?'/?rtc_route=udp':'/'),{waitUntil:'domcontentloaded'});
    await page.waitForFunction(()=>window.qwenDemo?.listening && qwenDemo.mic && qwenDemo.ready &&
      qwenDemo.wakeState==='waiting' && document.querySelector('#avatar').videoWidth===1080,null,{timeout:40000});
    let reconnectMs;
    if(mode==='reconnect'){
      await page.evaluate(()=>{
        window.disconnected={mic:qwenDemo.mic,pc:qwenDemo.pc,session:qwenDemo.session,at:performance.now()};
        qwenDemo.ws.close();
      });
      await page.waitForFunction(()=>qwenDemo.session!==disconnected.session &&
        qwenDemo.pc && qwenDemo.pc!==disconnected.pc && qwenDemo.pc.connectionState==='connected' &&
        qwenDemo.ready && qwenDemo.listening && qwenDemo.wakeState==='waiting' &&
        qwenDemo.mic && qwenDemo.mic!==disconnected.mic && !disconnected.mic.active() &&
        disconnected.mic.stream.getTracks().every(t=>t.readyState==='ended') &&
        document.querySelector('#avatar').videoWidth===1080,null,{timeout:40000});
      reconnectMs=await page.evaluate(()=>Math.round(performance.now()-disconnected.at));
    }
    await page.evaluate(()=>{
      window.checks=[];
      window.probe={presentation:0,maxGap:0,over120:0,wakeMs:[],residualMs:[],wakeChecks:0,wakeTrace:[]};
      const display=document.querySelector('#avatar');
      let lastFrame=null;
      // One callback can cover multiple submissions to the browser compositor.
      // Preserve the old callback rate for comparison with previous runs.
      function presented(now,meta){
        probe.submitted=meta.presentedFrames;
        if(lastFrame!=null){
          probe.maxGap=Math.max(probe.maxGap,Math.round(now-lastFrame));
          if(now-lastFrame>120)probe.over120++;
        }
        lastFrame=now;
        probe.presentation++;
        display.requestVideoFrameCallback(presented);
      }
      display.requestVideoFrameCallback(presented);
      // Pair the last above-threshold worklet frame with the local WebSocket
      // enqueue, without retaining PCM or mixing clocks between hosts.
      window.tailStats=[];
      const latency=qwenDemo.latency,input=latency.input.bind(latency),send=qwenDemo.ws.send.bind(qwenDemo.ws);
      let last=null,current=null;
      latency.input=(db,at,floor,wall)=>{
        input(db,at,floor,wall);
        current=db>=floor?{workletMs:Math.round(qwenDemo.mic.context.currentTime*1000-at),t:wall}:null;
      };
      qwenDemo.ws.send=data=>{
        send(data);
        if(current&&typeof data!=='string'){
          last={workletMs:current.workletMs,t:current.t,sendMs:+(performance.now()-current.t).toFixed(2),
                bufferedBytes:qwenDemo.ws.bufferedAmount};
          current=null;
        }
      };
      // The page's latency statistic needs a reliable end-of-input time.
      // A joint command may finish before interruption is acknowledged,
      // clearing that timestamp. Independently verify actual remote sound
      // during each playback, without retaining audio or reporting a latency
      // for an input boundary we cannot establish.
      const {meter,context}=qwenDemo.mic;
      const video=document.querySelector('#avatar');
      meter.port.addEventListener('message',({data})=>{
        const active=checks.findLast(e=>e.type==='playing' || e.type==='interrupted');
        if(active?.type==='interrupted'&&Number.isFinite(data)){
          const at=performance.now()-active.at;
          if(at>=0)probe.residualMs[probe.residualMs.length-1]=Math.round(at);
        }
        if(active?.type==='playing'&&active.audible===0&&active.welcome&&data>=active.clock&&Number.isFinite(data)){
          probe.wakeMs.push(Math.round(performance.now()-active.welcome));
        }
        if(active?.type!=='playing'||data<active.clock||!Number.isFinite(data)||
            video.paused||video.muted||video.volume<=0)return;
        active.audible++;
        if(active.wakeSample && active.audible<=2){
          const field=active.audible===1?'firstMs':'secondMs';
          active.wakeSample[field]=Math.round(performance.now()-active.at);
        }
      });
      qwenDemo.ws.addEventListener('close',()=>checks.push({type:'close'}));
      qwenDemo.ws.addEventListener('message',m=>{
        const e=JSON.parse(m.data);
        if(e.type==='playing'){
          const welcome=checks.some(x=>x.type==='wake_detected')&&last?.t;
          const wake=checks.findLast(x=>x.type==='wake_detected');
          const at=performance.now();
          const wakeSample=wake&&!checks.some(x=>x.type==='playing')?
            {playMs:Math.round(at-wake.at),firstMs:null,secondMs:null}:null;
          if(wakeSample)probe.wakeTrace.push(wakeSample);
          checks.push({type:e.type,welcome,id:e.response_id,voice:e.timing?.source==='voice',
            clock:context.currentTime*1000,at,audible:0,wakeSample});
        }else if(e.type==='speech_stopped'){
          tailStats.push(last && {workletMs:last.workletMs,sendMs:last.sendMs,bufferedBytes:last.bufferedBytes});
          last=null;
          checks.push({type:e.type,noBoundary:qwenDemo.latency.end==null});
        }else if(['error','transcription_failed','interrupted','playback_done','wake_detected',
            'assistant_text','user_text','wake_state'].includes(e.type)){
          if(e.type==='interrupted')probe.residualMs.push(0);
          if(e.type==='wake_detected')probe.wakeChecks++;
          checks.push({type:e.type,source:e.source,state:e.state,text:e.text,at:performance.now()});
        }
      });
    });
    await wait(600);
    const before=await page.evaluate(videoStats);
    const idleChecks=[];
    async function checkStandby(ms){
      // Leave the RTC peer and real microphone graph intact. No audio input
      // or keep-alive speech during this interval.
      const start=await page.evaluate(videoStats);
      await page.evaluate(()=>{window.standbyPeer=qwenDemo.pc;window.standbyMic=qwenDemo.mic;});
      const index=await page.evaluate(()=>checks.length);
      await wait(ms);
      const standby=await page.evaluate(index=>{
        const v=document.querySelector('#avatar');
        const quiet=checks.slice(index).every(e=>e.type==='wake_state');
        return quiet && qwenDemo.ready && qwenDemo.mic && qwenDemo.listening &&
          qwenDemo.pc===standbyPeer && qwenDemo.mic===standbyMic &&
          !qwenDemo.provider && qwenDemo.wakeState==='waiting' &&
          qwenDemo.pc.connectionState==='connected' && v.videoWidth===1080 && v.videoHeight===1920;
      },index);
      assert.ok(standby,'The display did not enter quiet standby on the same connection');
      if(mode==='standby'){
        await page.evaluate(async()=>{
          window.beforeSuspend=standbyMic.lastPacket;
          await standbyMic.context.suspend();
        });
        await page.waitForFunction(()=>standbyMic===qwenDemo.mic && standbyPeer===qwenDemo.pc &&
          standbyMic.context.state==='running' && standbyMic.lastPacket>beforeSuspend,
          null,{timeout:8500});
      }
      const end=await page.evaluate(videoStats);
      assert.ok(end.decoded>start.decoded,'No video progress during standby');
      idleChecks.push({seconds:Math.round((end.at-start.at)/1000),
        decoded:end.decoded-start.decoded, freezes:end.freezes-start.freezes,
        dropped:end.dropped-start.dropped,lost:end.lost-start.lost});
    }
    if(mode==='busy')await checkBusy(browser,origin);
    const results=[],postStop=[],timingGaps=[],shortInputs=[],interruptMs=[],lengths=[];
    const standbyMode=['standby','idle','extended'].includes(mode);
    let meteredPlays=0, meteredVoice=0;
    const edge=mode==='edge';
    const mixed=mode==='dialogue'||mode==='stops'||mode==='phrases'||mode==='direct'||edge;
    const clipDelays=[];
    let omittedPrefix=0;
    async function expect(clip,kind,minimum=1,timeout=18000){
      await page.waitForFunction(({kind,minimum})=>checks.filter(e=>e.type===kind).length>=minimum ||
        checks.some(e=>['error','close','transcription_failed'].includes(e.type)),{kind,minimum},{timeout})
        .catch(()=>{throw Error(clip+' timed out waiting for '+kind);});
      assert.ok(await page.evaluate(()=>!checks.some(e=>['error','close','transcription_failed'].includes(e.type))),clip);
    }
    async function speak(clip,command,delay){
      if(delay===undefined){
        await wait(mixed?950:1000); // outside the previous reply's acoustic tail
        await page.evaluate(base=>{checks.length=0;playClip(base);},clips[clip]);
      }else{
        // Measured from the voice interrupt notification to starting the
        // original test clip. The clip includes its own leading silence.
        clipDelays.push(await page.evaluate(async ({base,delay})=>{
          const ack=checks.findLast(e=>e.type==='interrupted').at;
          await new Promise(done=>setTimeout(done, Math.max(0,ack+delay-performance.now())));
          checks.length=0;
          playClip(base);
          return Math.round(performance.now()-ack);
        },{base:clips[clip],delay}));
      }
      await expect(clip,'playing');
      if(command){
        await wait(790);
        await page.evaluate(base=>{window.interruptStart=performance.now();playClip(base);},clips[command]);
        if(command!=='talk3'){
          await expect(command,'interrupted',1,7000);
          interruptMs.push(await page.evaluate(()=>Math.round(
            checks.find(e=>e.type==='interrupted').at-interruptStart)));
        }
      }
      const stop=command==='stop'||command==='pause';
      const next=['joint','ask','wakeask','team'].includes(command);
      if(next)await expect(command,'playing',2);
      if(!stop)await expect(command||clip,'playback_done',1,125000);
      if(clip==='bye'){
        await page.waitForFunction(()=>qwenDemo.wakeState==='waiting' && !qwenDemo.provider,null,{timeout:9000});
      }
      if(!edge || !stop)await wait(mixed?350:520);
      const result=await page.evaluate(()=>{
        const count=type=>checks.filter(e=>e.type===type).length;
        const question=checks.findLast(e=>e.type==='user_text')?.text||'';
        const last=checks.findLast(e=>e.type==='assistant_text')?.text||'';
        const ack=checks.filter(e=>e.type==='interrupted');
        const video=document.querySelector('#avatar');
        const plays=checks.filter(e=>e.type==='playing');
        // Freeze the original verdict before any diagnostic tail measurement.
        const sample=plays[0]?.wakeSample;
        if(sample){
          const done=checks.find(e=>e.type==='playback_done'&&e.at>=plays[0].at);
          sample.doneMs=done?Math.round(done.at-plays[0].at):null;
          sample.checkedMs=Math.round(performance.now()-plays[0].at);
          sample.countAtCheck=plays[0].audible;
        }
        const voice=plays.filter(e=>e.voice);
        const missing=voice.filter(e=>!qwenDemo.latency.history.some(row=>row.response_id===e.id));
        return {chars:question.replace(/[^\u4e00-\u9fff]/g,'').length,
          spoken:count('playing'),ended:count('playback_done'),wakes:count('wake_detected'),
          metered:plays.filter(e=>e.audible>=2).length,voice:voice.length,
          missing:missing.length,noBoundary:checks.filter(e=>e.type==='speech_stopped'&&e.noBoundary).length,
          questions:count('user_text'),interrupts:ack.map(x=>x.source),wake:qwenDemo.wakeState,
          heard:/听/.test(question) && /听|可以|清楚|能/.test(last),
          omitted:/^详细介绍一下示例馆的主要成果[。？?，,！!]*$/.test(checks.find(e=>e.type==='user_text')?.text||''),
          hasTeamQuestion:/多少.{0,3}党员/.test(question),
          hasYearQuestion:/哪.{0,2}年/.test(question),
          team:/(?:^|[^\d一二三四五六七八九十百千])(?:12|十二)\s*(?:名|位|人|个)/.test(last),
          year:/(?:^|\D)2014(?!\d)|二[〇零]一四/.test(last),
          ready:qwenDemo.ready && qwenDemo.listening && qwenDemo.pc?.connectionState==='connected' &&
            video.videoWidth===1080 && video.videoHeight===1920,
          failures:checks.some(e=>['error','close','transcription_failed'].includes(e.type))};
      });
      const label=command||clip;
      assert.ok(result.ready && !result.failures,label);
      assert.equal(result.wake,clip==='bye'?'waiting':'awake',label);
      assert.equal(result.spoken,next?2:1,label);
      assert.equal(result.metered,result.spoken,label+' missing remote audio after playback notice');
      meteredPlays+=result.metered;
      meteredVoice+=result.voice;
      if(result.missing)timingGaps.push({step:label,missing:result.missing,noBoundary:result.noBoundary});
      assert.equal(result.ended,stop?0:1,label);
      assert.equal(result.wakes,clip==='wake'?1:0,label);
      assert.equal(result.questions,clip==='wake'?0:next?2:1,label);
      assert.deepEqual(result.interrupts,next||stop?['voice']:[],label);
      if(clip==='team'||['ask','joint'].includes(command)){
        assert.ok(result.hasTeamQuestion,label+' missing the question about party membership');
        assert.ok(result.team,label+' incorrect member count');
      }
      if(command==='team'){
        assert.ok(result.hasTeamQuestion && result.chars>=8 && result.team,'Incomplete direct question or answer');
      }
      if(clip==='year'||command==='wakeask'){
        assert.ok(result.hasYearQuestion,label+' missing the question about the year');
        assert.ok(result.year,label+' incorrect year');
      }
      if(clip==='listen')assert.ok(result.heard,label);
      if(!command&&clip!=='wake')lengths.push({clip,chars:result.chars});
      if(clip==='long')assert.ok(result.chars>=16,'Incomplete long question');
      if(['listen','year','team'].includes(clip)&&result.chars<(clip==='year'?10:8)){
        shortInputs.push({clip,chars:result.chars,afterStop:delay!==undefined});
        if(mode?.startsWith('gap')||mode==='onset')assert.fail('Short transcript after pause '+clip);
      }
      if(clip==='intro' && result.omitted)omittedPrefix++;
      results.push(label);
    }
    for(let group=0; group<(mode==='soak'?3:1); group++){
      for(const clip of ['wake','year','team','listen'])await speak(clip);
      if(mode==='soak')await checkStandby(80000);
    }
    if(mode==='long')await speak('long');
    if(mode==='ordinary'){
      for(const clip of ['year','team','listen'])await speak(clip);
    }
    if(standbyMode){
      for(const ms of (mode==='extended'?[7200000]:mode==='idle'?[47000]:[190000,45000])){
        await checkStandby(ms);
        for(const clip of ['wake','year','team','listen'])await speak(clip);
        assert.ok(await page.evaluate(()=>qwenDemo.pc===standbyPeer && qwenDemo.mic===standbyMic));
      }
    }
    if(mode==='stops'||edge){
      for(let i=0;i<3;i++){
        await speak('intro','stop');
        const index=await page.evaluate(()=>qwenDemo.latency.history.length);
        await speak(edge && i===1?'year':'team',undefined,edge?[105,160,145][i]:undefined);
        const ms=await page.evaluate(index=>qwenDemo.latency.history.slice(index)
          .findLast(row=>row.source==='voice' && Number.isFinite(row.voice_to_remote_ms))?.voice_to_remote_ms,index);
        assert.ok(ms>0,'Missing speech measurement after stop');
        postStop.push(ms);
      }
    }
    if(mode==='phrases'){
      for(const command of ['ask','wakeask','ask','ask'])await speak('intro',command);
    }
    if(mode==='direct'){
      for(let i=0;i<3;i++)await speak('intro','team');
    }
    if(mode==='dialogue'){
      await speak('intro','stop');
      await speak('team');
      await speak('intro','ask');
      await speak('intro','wakeask');
      await speak('intro','joint');
      await speak('year','talk3');
      await speak('bye');
      await speak('wake');
      await speak('team');
    }
    const after=await page.evaluate(videoStats);
    const turns=await page.evaluate(()=>qwenDemo.latency.history
      .filter(x=>x.source==='voice' && Number.isFinite(x.voice_to_remote_ms))
      .map(x=>({firstMs:x.voice_to_remote_ms,asrMs:x.tail_to_stop_ms,
        modelMs:x.stop_to_pcm_ms,renderMs:x.pcm_to_play_ms,browserMs:x.play_notice_to_sound_ms})));
    if(mode==='long')assert.equal(turns.length,4);
    else if(mode==='stops'||edge)assert.ok(turns.length>=6,'Missing ordinary answers or follow-ups');
    else if(mode==='direct'){
      assert.equal(turns.length,9,'Expected timing for every ordinary, interrupted and direct reply');
      assert.deepEqual(timingGaps,[]);
    }
    else if(mode==='phrases')assert.ok(turns.length>=7,'Missing interrupted answers or follow-ups');
    else if(mode==='dialogue')assert.ok(turns.length>=10,'Missing browser audio observations');
    else assert.equal(turns.length,['soak','standby'].includes(mode)?9:standbyMode||mode==='ordinary'?6:3,'Expected one observed response for each ordinary question');
    if(mode==='relay'||mode==='relay_tcp'){
      assert.equal(after.type,'relay');
      assert.equal(after.relay,mode==='relay'?'udp':'tcp');
    }
    const diff=k=>after[k]-before[k];
    const metrics=await page.evaluate(()=>window.probe);
    const summary={lengths,reconnectMs,probe:metrics,samePeer:Boolean(before.peerAddress)&&before.peerAddress===after.peerAddress,
      presentedFps:Math.round(diff('presented')*10000/diff('at'))/10,
      submittedFps:Math.round(diff('submitted')*10000/diff('at'))/10,
      nack:diff('nack'),pli:diff('pli'),keys:diff('keys'),
      input:await page.evaluate(()=>tailStats),shortInputs,
      remoteAudio:turns.length,meteredPlays,meteredVoice,timingGaps,
      route:after.type,protocol:after.protocol,peerPort:after.peerPort,remoteType:after.remoteType,
      sameRoute:before.type===after.type && before.protocol===after.protocol && before.peerPort===after.peerPort,
      width:after.width,height:after.height,audioLost:diff('audioLost'),concealed:diff('concealed'),
      videoBytes:diff('videoBytes'),audioBytes:diff('audioBytes'),interruptMs,
      seconds:Math.round(diff('at')/1000),
      relay:after.relay,fps:Math.round(diff('decoded')*10000/diff('at'))/10,
      freezes:diff('freezes'),freezeMs:diff('freezeMs'),framesDropped:diff('dropped'),
      lost:diff('lost'),turns,
      omittedPrefix:mode==='phrases'?omittedPrefix:undefined,
      clipDelaysMs:edge?clipDelays:undefined,afterStopMs:postStop.length?postStop:undefined};
    assert.ok(Number.isFinite(summary.fps)&&summary.fps>0,'Video never decoded');
    assert.ok(Number.isFinite(summary.freezes)&&Number.isFinite(summary.framesDropped),'Missing video measurements');
    assert.equal(after.width,1080);
    assert.equal(after.height,1920);
    assert.deepEqual(errors,[]);
    if(mode==='soak'||standbyMode){
      summary.idleChecks=idleChecks;
      const [minimum,count]=mode==='idle'?[47,1]:mode==='extended'?[7200,1]:mode==='soak'?[300,3]:[300,2];
      assert.ok(summary.seconds>=minimum && idleChecks.length===count);
    }
    return {passed:results,...summary};
  }finally{await page.close();}
}
module.exports={prepare};
