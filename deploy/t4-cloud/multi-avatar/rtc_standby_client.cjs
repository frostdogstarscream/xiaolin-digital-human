'use strict';
// Runs on a new disposable loopback page only. No real microphone, text or
// wake command. Network paths are selected by the original browser hooks.
function silence(){
  if(!['https://127.0.0.1:6445'].includes(location.origin)||window.top!==window)return;
  const state=window.standbyCounters={mic:0,model:0,text:0,failures:0};
  navigator.mediaDevices.getUserMedia=async()=>{
    const audio=new AudioContext();
    const silent=audio.createMediaStreamDestination();
    await audio.resume();
    ++state.mic;
    return silent.stream;
  };
  const Socket=window.WebSocket;
  window.WebSocket=class extends Socket{
    constructor(...args){
      super(...args);
      this.addEventListener('message',event=>{
        if(typeof event.data!=='string')return;
        try{
          const msg=JSON.parse(event.data);
          if(msg.type==='user_text'||msg.type==='assistant_text')state.text++;
          if(msg.type==='provider_connected'||msg.type==='coordinating')state.model++;
        }catch{state.failures++;}
      });
    }
    send(data){
      if(typeof data==='string'){
        const msg=JSON.parse(data);
        if(['text','wake','ask'].includes(msg.type)){
          ++state.text;
          throw Error('Only standby is allowed');
        }
      }
      return super.send(data);
    }
  };
}

async function snapshot(host){
  const q=window.qwenDemo,video=document.querySelector('#avatar');
  if(!q?.pc||!video)throw Error('Missing peer');
  const pc=q.pc,report=await pc.getStats(),values=[...report.values()];
  const tx=values.filter(x=>x.type==='transport'&&x.selectedCandidatePairId);
  const tr=tx[0],pair=report.get(tr?.selectedCandidatePairId);
  const l=report.get(pair?.localCandidateId),r=report.get(pair?.remoteCandidateId);
  const local=l?.candidateType;
  const route=local==='relay'&&['udp','tcp'].includes(l?.relayProtocol)?l.relayProtocol:
    local==='prflx'&&l.relayProtocol==null?'direct':'other';
  // Include the observed remote address comparison as a boolean only.
  const config=pc.getConfiguration();
  const urls=(config.iceServers||[]).flatMap(s=>[].concat(s.urls));
  const turns=urls.filter(u=>/^turns?:/i.test(u));
  const matches=u=>typeof u==='string'&&u.startsWith('turn:'+host+':')&&
    u.endsWith('?transport='+route);
  const endpoint=route==='direct'?r?.address===host:
    ['tcp','udp'].includes(route)&&(matches(l?.url)||(!l?.url&&turns.length>0&&turns.every(matches)));
  const receive=kind=>{
    const rows=values.filter(r=>r.type==='inbound-rtp'&&r.kind===kind&&r.bytesReceived>0);
    if(rows.length!==1)return null;
    const stat=rows[0],item={};
    for(const k of ['bytesReceived','packetsReceived','packetsLost','framesDecoded','framesDropped',
                    'framesReceived','freezeCount','frameWidth','frameHeight','framesPerSecond',
                    'concealedSamples','silentConcealedSamples','totalSamplesReceived']){
      if(Number.isSafeInteger(stat[k]))item[k]=stat[k];
    }
    if(Number.isFinite(stat.totalFreezesDuration))item.freezeMs=Math.round(stat.totalFreezesDuration*1000);
    const codec=report.get(stat.codecId)?.mimeType?.toLowerCase();
    item.codec=['audio/opus','video/h264'].includes(codec)?codec:'other';
    return item;
  };
  return {
    counters:window.standbyCounters,
    idle:!!(q.pc===pc&&q.ready&&q.listening&&q.mic&&!q.provider&&q.wakeState==='waiting'&&
            !q.userSpeaking&&!q.speaking&&!q.thinking&&!q.coordinating&&q.ws?.readyState===1),
    connected:!!(tx.length===1&&tr.dtlsState==='connected'&&pair?.nominated===true&&
      pair.state==='succeeded'&&pair.bytesSent>0&&pair.bytesReceived>0&&
      pc.connectionState==='connected'&&l?.protocol==='udp'&&r?.protocol==='udp'),
    route,endpoint,serverMatch:r?.address===host,turnMatch:matches(l?.url),
    visible:!document.hidden&&!video.paused&&!video.ended,
    width:video.videoWidth,height:video.videoHeight,
    video:receive('video'),audio:receive('audio'),
    overflow:window.trialFrameOverflow,
    events:window.trialEvents,
    frames:window.trialFrames
  };
}

function guard(h,key,started){
  const note=h?.standby_fixture;
  if(!/^[a-f0-9]{12}$/.test(key)||h?.release_id!==key||h.video_fps!==50||h.render_error||
     h.provider_connected!==false||h.session_present!==started||h.rtc_connected!==started||
     !note||note.version!==1||note.model!==0||note.external!==0)
    throw Error('Not the isolated idle test');
}

async function measure({browser,health,host,key,instrument,install,scenario}){
  const origin='https://127.0.0.1:6445';
  guard(await health(),key,false);
  const page=await browser.newPage({ignoreHTTPSErrors:true,viewport:{width:1070,height:800},deviceScaleFactor:1.2});
  let refused=0,errors=0,stage='initial';
  try{
    page.on('pageerror',()=>++errors);
    await page.route('**/*',req=>{
      if(new URL(req.request().url()).origin!==origin){++refused;return req.abort();}
      return req.continue();
    });
    await page.addInitScript(silence);
    await instrument(page,'basic');
    await install(page,scenario);
    stage='navigation';
    await page.goto(origin+'/',{waitUntil:'domcontentloaded'});
    stage='media';
    await page.waitForFunction(()=>window.qwenDemo?.wakeState==='waiting'&&qwenDemo.ready&&qwenDemo.mic&&
      document.querySelector('#avatar')?.videoWidth===1080,null,{timeout:6000});
    // The legacy questionsMs marker is the end of the idle observation.
    // Let the last callback land. There is no question in this study.
    await page.waitForTimeout(550);
    const report=await page.evaluate(snapshot,host);
    stage='final_guard';
    const end=await health();
    guard(end,key,true);
    report.gateway={h264:end.video_codec?.toUpperCase()==='H264',listening:end.wake_listening===true,
      micBytes:Number.isSafeInteger(end.mic_bytes)?end.mic_bytes:null,
      model:end.standby_fixture.model,external:end.standby_fixture.external};
    stage='complete';
    return {stage,errors,refused,version:browser.version(),report};
  }catch{
    // Keep partial numeric evidence without arbitrary page/exception text.
    const report=await page.evaluate(snapshot,host).catch(()=>null);
    return {stage,errors,refused,version:browser.version(),report};
  }finally{await page.close();}
}

module.exports={silence,snapshot,guard,measure};
