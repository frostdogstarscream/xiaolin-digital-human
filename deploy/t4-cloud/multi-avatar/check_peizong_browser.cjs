// Node 20+ with Playwright and local Chrome. Fixed loopback candidate, no real microphone.
'use strict';
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const origin = 'http://127.0.0.1:18778';
const release = process.argv[2];
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));

async function health(){
  const response = await fetch(origin+'/api/health', {redirect:'error', signal:AbortSignal.timeout(4500)});
  assert.equal(response.status, 200);
  const h = await response.json();
  assert.equal(h.release_id, release);
  assert.equal(h.kiosk, true);
  assert.equal(h.avatar_id,'peizong');
  assert.equal(h.material_version,'peizong-phase1-D-hair');
  assert.equal(h.model, 'doubao-seeduplex-3.0');
  assert.equal(h.video_fps, 50);
  assert.ok(!h.render_error);
  return h;
}

async function idle(){
  for(let attempt=0; attempt<60; attempt++){
    const h = await health();
    if(!h.session_present && !h.provider_connected && !h.audio_queue &&
       !h.rtc_connected && h.lifecycle.opened===h.lifecycle.closed)return h;
    await wait(250);
  }
  throw Error('Previous session did not release its media');
}

async function stopBeforeOffer(page){
  await page.evaluate(async ()=>{
    const ws = new WebSocket('ws://127.0.0.1:18778/ws');
    await new Promise((resolve,reject)=>{
      const timer = setTimeout(()=>{ws.close();reject(Error('Control timeout'));},6000);
      let ready = false;
      ws.onmessage = msg=>{
        if(JSON.parse(msg.data).type==='ready'){
          ready=true;
          ws.close(1000);
        }
      };
      ws.onclose = ()=>{
        clearTimeout(timer);
        if(ready)resolve();
        else reject(Error('No ready event'));
      };
    });
  });
  await idle();
}

function injectFakeMicrophone(){
  window.testStreams=[];
  // The first permission result is deliberately held across a control reconnect.
  navigator.mediaDevices.getUserMedia=async ()=>{
    const audio=new AudioContext();
    const dst=audio.createMediaStreamDestination();
    const entry={audio,stream:dst.stream};
    window.testStreams.push(entry);
    if(window.testStreams.length===1)await new Promise(done=>{entry.allow=done;});
    return dst.stream;
  };
}

async function exercise(browser, restricted){
  const errors=[];
  const page=await browser.newPage({viewport:{width:1070,height:800},deviceScaleFactor:1.2});
  page.on('pageerror',e=>errors.push(e.name));
  await page.goto(origin+'/api/health');
  for(let i=0; i<8; i++)await stopBeforeOffer(page);
  const until=predicate=>page.waitForFunction(predicate,null,{timeout:40000});
  await page.addInitScript(injectFakeMicrophone);
  if(restricted){
    await page.addInitScript(()=>{
      // Fail even accessing the object, then simulate a full store on writes.
      Object.defineProperty(window,'localStorage',{configurable:true,
        get(){throw new DOMException('blocked','SecurityError');}});
      window.testUseQuota=()=>Object.defineProperty(window,'localStorage',{value:{
        getItem(){return null;},
        setItem(){throw new DOMException('full','QuotaExceededError');}
      }});
    });
    const script='**/demo.js*';
    await page.route(script,route=>route.abort());
    await page.goto(origin+'/',{waitUntil:'domcontentloaded'});
    const link=page.locator('#boot-retry');
    await link.waitFor({state:'visible',timeout:15000});
    assert.equal(await page.locator('#holo-role-badge').textContent(),'范晓晴 · 劳模创新示例馆');
    assert.equal(await page.locator('#holo-wake-word').textContent(),'你好范总');
    assert.equal(await page.locator('#holo-samples .holo-sample-chip').count(),3);
    assert.equal(await page.locator('#mic').isVisible(),false);
    assert.equal((await health()).session_present,false);
    await page.unroute(script);
    await link.click();
    await until(()=>window.qwenDemo?.ready && document.querySelector('#avatar').videoWidth===1080);
    await wait(500);
    assert.deepEqual(await page.evaluate(()=>[qwenDemo.wantMic, testStreams.length]),[false,0]);
    await page.evaluate(()=>window.testUseQuota());
    await page.locator('#mic').click();
  }else{
    await page.goto(origin+'/',{waitUntil:'domcontentloaded'});
  }
  const listening=()=>until(()=>window.qwenDemo?.ready && qwenDemo.listening && !!qwenDemo.mic
                            && document.querySelector('#avatar').videoWidth===1080);
  await until(()=>!!window.testStreams[0]?.allow);
  await page.evaluate(()=>{
    for(let i=0;i<4;i++)document.querySelector('#sound-prompt').click();
  });
  await wait(300);
  assert.equal(await page.evaluate(()=>testStreams.length),1);
  await page.evaluate(()=>qwenDemo.ws.close());
  await listening();
  await page.evaluate(()=>testStreams[0].allow());
  await until(()=>testStreams[0].stream.getAudioTracks()[0].readyState==='ended');
  assert.deepEqual(await page.evaluate(()=>[
    testStreams.length, qwenDemo.mic.stream===testStreams[1].stream,
    qwenDemo.events.filter(e=>e.type==='listen_ready').length]),[2,true,1]);

  // Lose a device. The old capture should be torn down before the next tap.
  await page.evaluate(()=>{
    window.lastContext=qwenDemo.mic.context;
    qwenDemo.mic.stream.getAudioTracks()[0].dispatchEvent(new Event('ended'));
  });
  await until(()=>!qwenDemo.mic && lastContext.state==='closed');
  await page.evaluate(()=>document.querySelector('#sound-prompt').click());
  await listening();
  // Reopen the capture without renegotiating the RTC peer.
  for(let i=0; i<4; i++){
    await page.evaluate(()=>{
      window.lastContext=qwenDemo.mic.context;
      document.querySelector('#mic').click();
      document.querySelector('#mic').click();
    });
    await listening();
    assert.equal(await page.evaluate(()=>lastContext.state),'closed');
  }
  // Browser lifecycle simulation includes a back/forward-cache restore.
  await page.evaluate(()=>{
    window.lastContext=qwenDemo.mic.context;
    window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}));
  });
  await until(()=>!qwenDemo.ws && !qwenDemo.pc && !qwenDemo.mic && lastContext.state==='closed');
  await idle();
  await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
  await listening();
  await page.evaluate(()=>qwenDemo.ws.close());
  await until(()=>!qwenDemo.ready);
  await listening();
  const counts=await page.evaluate(()=>({
    requests:testStreams.length,
    liveTracks:testStreams.flatMap(r=>r.stream.getAudioTracks()).filter(t=>t.readyState==='live').length,
    listenReady:qwenDemo.events.filter(e=>e.type==='listen_ready').length,
    video:[document.querySelector('#avatar').videoWidth,document.querySelector('#avatar').videoHeight]
  }));
  assert.equal(await page.locator('#boot-retry').count(),0);
  assert.equal(await page.locator('#holo-role-badge').textContent(),'范晓晴 · 劳模创新示例馆');
  assert.equal(await page.locator('#holo-samples .holo-sample-chip').count(),3);
  assert.equal(await page.locator('#holo-wake-word').textContent(),'你好范总');
  assert.equal(counts.liveTracks,1);
  assert.equal(counts.requests,9);
  assert.equal(counts.listenReady,8);
  assert.deepEqual(counts.video,[1080,1920]);
  await page.evaluate(()=>Promise.all(testStreams.map(r=>r.audio.close())));
  await page.close();
  assert.deepEqual(errors,[]);
  return counts;
}

// Exercise an offer that the server accepts, but the browser never applies.
// There must be no queued or played media while a prepared renderer waits.
async function abandonOffer(browser){
  const rows=[];
  for(let i=0;i<4;i++){
    const page=await browser.newPage();
    try{
      await page.addInitScript(()=>{
        localStorage.setItem('xiaolin_auto_mic','0');
        RTCPeerConnection.prototype.setRemoteDescription=async function(answer){
          if(answer.type!=='answer')throw Error('Invalid answer');
          window.answerHeld=true;
          await new Promise(()=>{});
        };
      });
      await page.goto(origin+(i%2?'/?rtc_route=udp':'/'),{waitUntil:'domcontentloaded'});
      await page.waitForFunction(()=>window.answerHeld,null,{timeout:30000});
      if(i>=2)await wait(1600);
      const h=await health();
      assert.equal(h.session_present,true);
      assert.equal(h.rtc_connected,false);
      assert.equal(h.render_stats.video_frames,0);
      assert.equal(h.render_stats.speech_frames,0);
      assert.equal(h.audio_queue,0);
      assert.equal(h.provider_connected,false);
      if(i>=2)assert.ok(h.render_stats.render_warmup_ms>0);
      rows.push({warmupMs:h.render_stats.render_warmup_ms||0,frames:h.render_stats.video_frames});
    }finally{await page.close();}
    await idle();
  }
  return {abandoned:rows};
}

// Measure first presentation on a new peer, without opening the microphone.
async function firstVideo(browser){
  const rows=[];
  for(let i=0;i<6;i++){
    const page=await browser.newPage({viewport:{width:1070,height:800},deviceScaleFactor:1.2});
    const errors=[];
    page.on('pageerror',e=>errors.push(e.name));
    try{
      await page.addInitScript(()=>{
        if(window!==window.top)return;
        localStorage.setItem('xiaolin_auto_mic','0');
        window.startupStats={requests:0};
        navigator.mediaDevices.getUserMedia=async()=>{
          startupStats.requests++;
          throw Error('Microphone disabled for startup tests');
        };
        const stamp=()=>Math.round(performance.now());
        const Peer=window.RTCPeerConnection;
        window.RTCPeerConnection=class extends Peer{
          constructor(config){
            super(config);
            startupStats.peer=stamp();
            this.addEventListener('connectionstatechange',()=>{
              if(this.connectionState==='connected')startupStats.connected??=stamp();
            });
          }
        };
        document.addEventListener('DOMContentLoaded',()=>{
          const video=document.querySelector('#avatar');
          video.requestVideoFrameCallback(()=>{
            startupStats.frame=stamp();
            startupStats.size=[video.videoWidth,video.videoHeight];
          });
        },{once:true});
      });
      const relay=i%2===1;
      await page.goto(origin+(relay?'/?rtc_route=udp':'/'),{waitUntil:'domcontentloaded'});
      await page.waitForFunction(()=>startupStats.frame && startupStats.connected && window.qwenDemo?.ready,
                                 null,{timeout:40000});
      await wait(2300);
      const result=await page.evaluate(async()=>{
        const s=await qwenDemo.pc.getStats();
        const values=[...s.values()];
        const v=values.find(x=>x.type==='inbound-rtp' && x.kind==='video');
        const tr=values.find(x=>x.type==='transport' && x.selectedCandidatePairId);
        const local=s.get(s.get(tr?.selectedCandidatePairId)?.localCandidateId);
        const {peer,connected,frame,requests,size}=startupStats;
        return {requests,size,activeMic:!!qwenDemo.mic,route:local?.candidateType,relay:local?.relayProtocol,
          pageMs:frame,peerMs:frame-peer,connectedMs:frame-connected,decoded:v?.framesDecoded,
          lost:v?.packetsLost,freezes:v?.freezeCount,dropped:v?.framesDropped};
      });
      if(relay)assert.equal(result.relay,'udp');
      assert.deepEqual(errors,[]);
      assert.deepEqual(result.size,[1080,1920]);
      assert.equal(result.requests,0);
      assert.equal(result.activeMic,false);
      assert.ok(result.decoded>1 && result.connectedMs>=0);
      const {render_stats:stats}=await health();
      assert.ok(stats.video_frames>1);
      result.warmupMs=stats.render_warmup_ms;
      result.waitForTrackMs=stats.render_demand_wait_ms;
      rows.push(result);
    }finally{await page.close();}
    await idle();
  }
  return {startup:rows};
}

async function main(){
  assert.match(release||'',/^[a-f0-9]{12}$/, 'Provide the expected lab release ID');
  const [option, folder] = process.argv.slice(3);
  const omitted=option==='--omitted-prefix';
  const mode=omitted?'--phrases':option;
  const restricted=mode==='--restricted', startup=mode==='--startup';
  const abandon=mode==='--abandon';
  assert.ok(!mode || restricted || startup || abandon || (['--dialogue','--matrix','--stops','--edge','--phrases','--soak'].includes(mode) && folder),
    'Use --restricted, --startup, --abandon, or --dialogue, --stops, --edge, --phrases, --omitted-prefix, --soak or --matrix with the verified synthetic fixture directory');
  const initial=await health();
  if(mode==='--soak')assert.ok(initial.idle_timeout_seconds>0 && initial.idle_timeout_seconds<=60,
    'Extended checks require a candidate with an idle timer up to 60 s');
  assert.ok(!initial.session_present && !initial.provider_connected && !initial.rtc_connected);
  assert.equal(initial.knowledge_backend, 'peizong-qa-context');
  assert.equal(initial.settings.knowledge_enabled,true);
  const dialogue=mode && !restricted && !startup && !abandon && require('./peizong_voice_test.cjs').prepare(folder,omitted);
  const browser=await chromium.launch({channel:'chrome',headless:true,
    args:['--mute-audio','--no-proxy-server','--autoplay-policy=no-user-gesture-required',
          '--use-fake-device-for-media-stream']});
  try{
    const matrix=mode==='--matrix';
    let result;
    if(startup){
      result=await firstVideo(browser);
    }else if(abandon){
      result=await abandonOffer(browser);
    }else if(matrix){
      result={};
      for(const route of ['busy','relay','again']){
        result[route]=await dialogue(browser,origin,route);
        await idle();
      }
    }else{
      result=dialogue ? await dialogue(browser, origin, mode.slice(2)) : await exercise(browser,restricted);
    }
    const end=await idle();
    const opened=end.lifecycle.opened-(initial.lifecycle.opened||0);
    assert.equal(opened,startup ? 6 : abandon ? 4 : matrix ? 3 : dialogue ? 1 : 12);
    assert.equal(end.lifecycle.closed-(initial.lifecycle.closed||0),opened);
    if(startup || abandon){
      for(const key of ['encoder_prepared','encoder_bound','encoder_open_fallback','ice_finished_on_close']){
        result[key]=(end.lifecycle[key]||0)-(initial.lifecycle[key]||0);
      }
    }
    if(abandon)assert.equal(result.ice_finished_on_close,opened);
    if(mode==='--dialogue' || mode==='--stops' || mode==='--edge' || mode==='--phrases'){
      result.lifecycle={};
      for(const key of ['quiet_stops','voice_stops','stop_renewed','stop_retained','post_stop_inputs','stop_onsets_preserved','held_renewed','held_retained','command_followups','verified_followups']){
        result.lifecycle[key]=(end.lifecycle[key]||0)-(initial.lifecycle[key]||0);
      }
    }
    if(mode==='--phrases'){
      assert.equal(result.lifecycle.command_followups,4);
      assert.equal(result.lifecycle.quiet_stops+result.lifecycle.voice_stops,4);
      assert.ok(result.lifecycle.held_renewed>0,'No held speech changed provider');
      if(omitted){
        assert.ok(result.omittedPrefix>0,'The omitted title variant did not occur');
        assert.equal(result.lifecycle.held_renewed,4,'Incomplete topic handoff');
      }
    }
    if(mode==='--edge'){
      assert.equal(result.lifecycle.quiet_stops+result.lifecycle.voice_stops,3);
      assert.ok(result.lifecycle.stop_onsets_preserved>0,'No utterance straddled the echo shield');
    }
    if(mode==='--stops'){
      assert.equal(result.lifecycle.quiet_stops+result.lifecycle.voice_stops,3);
      assert.equal(result.lifecycle.post_stop_inputs,3);
      assert.ok(result.lifecycle.stop_renewed>0,'No catalog topic was renewed');
    }
    if(mode==='--dialogue'){
      for(const [key,count] of [['command_followups',3],['verified_followups',1]]){
        assert.equal((end.lifecycle[key]||0)-(initial.lifecycle[key]||0),count,key);
      }
    }
    for (const [key,count] of Object.entries(end.lifecycle)) {
      if (/(_errors|_timeouts?|_failed|_stalled)$/.test(key))assert.equal(count,initial.lifecycle[key]||0,key);
    }
    console.log(JSON.stringify({release,...result,opened,closed:opened}));
  }finally{await browser.close();}
}
main().catch(e=>{console.error(e.message.slice(0,400));process.exitCode=1;});
