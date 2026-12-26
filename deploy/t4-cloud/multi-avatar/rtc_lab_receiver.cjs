'use strict';
// Isolated headless Edge, no site, no microphone, no external ICE servers.
// Pipe protocol is private to the parent. Never log credentials, SDP or addresses.
const readline=require('node:readline');
const {observeDisplay}=require('./rtc_display_probe.cjs');
const {sampleClock}=require('./rtc_media_clock.cjs');
const emit=value=>process.stdout.write(JSON.stringify(value)+'\n');

function check(settings) {
  const {duration,server}=settings;
  if(settings.notice!==undefined)require('./rtc_notice_lab.cjs').check(settings);
  if(settings.speech !== undefined &&
     (settings.speech !== true || duration !== 20 || settings.gap || settings.fixture))
    throw Error('isolated speech trial only');
  if(!Number.isInteger(duration)||duration<2||duration>100)
    throw Error('duration');
  if(server && (typeof server.urls!=='string'|| !/^turn:127\.0\.0\.1:\d{4,5}\?transport=(tcp|udp)$/.test(server.urls) ||
      Number(server.urls.split(':')[2].split('?')[0])<1024||Number(server.urls.split(':')[2].split('?')[0])>65535||
      typeof server.credential!=='string' || typeof server.username!=='string' ||
      Object.keys(server).length!==3))
    throw Error('server');
}

async function sampleStats(){
  const all=window.gapLab?.capture?await window.gapLab.capture():await window.pc.getStats();
  const transport=[...all.values()].find(x=>x.type==='transport'&&x.selectedCandidatePairId);
  const pair=transport && all.get(transport.selectedCandidatePairId);
  const local=pair && all.get(pair.localCandidateId), remote=pair&&all.get(pair.remoteCandidateId);
  if(pair && !window.firstPair)window.firstPair=pair.id;
  const counters=(kind)=>{
    const tracks=[...all.values()].filter(x=>x.type==='inbound-rtp'&&x.kind===kind);
    const r=tracks[0];
    if(!r)return null;
    const codec=all.get(r.codecId);
    const row={codec:codec?.mimeType||null};
    if(window.cardStreamGuard)Object.assign(row,window.cardStreamGuard(r,codec,tracks.length===1));
    for(const key of ['bytesReceived','packetsReceived','packetsLost','nackCount','pliCount',
        'jitter','jitterBufferDelay','jitterBufferEmittedCount','framesReceived','framesDecoded',
        'framesDropped','framesPerSecond','freezeCount','totalFreezesDuration','totalDecodeTime',
        'frameWidth','frameHeight','concealedSamples','totalSamplesReceived','silentConcealedSamples',
        'concealmentEvents','removedSamplesForAcceleration','insertedSamplesForDeceleration',
        'jitterBufferMinimumDelay','jitterBufferTargetDelay','totalAudioEnergy','keyFramesDecoded','totalProcessingDelay','totalInterFrameDelay',
        'retransmittedPacketsReceived','retransmittedBytesReceived','totalPausesDuration']){
      if(Number.isFinite(r[key]))row[key]=r[key];
    }
    return row;
  };
  return {at:Math.round(performance.now()), ice:pc.iceConnectionState,
    samePair:!!pair && window.firstPair===pair.id,dtls:transport?.dtlsState, nominated:pair?.nominated,state:pair?.state,
    connected:pair?.state==='succeeded' && transport?.dtlsState==='connected',
    remoteLoop:remote?.address==='127.0.0.1', localLoop:local?.address==='127.0.0.1',
    local:local?.candidateType, protocol:local?.protocol, relay:local?.relayProtocol||null,
    rttMs:Number.isFinite(pair?.currentRoundTripTime)?Math.round(pair.currentRoundTripTime*1000):null,
    video:counters('video'),audio:counters('audio'),
    ...(window.noticeRecord?{native:window.noticeRecord(all)}:{}),
    ...(window.gapLab?{gap:window.gapLab.read(all)}:{})};
}

async function trial(browser,settings,input) {
  check(settings);
  const diagnostic=settings.fixture?require('./rtc_lab_decode.cjs'):null;
  if(diagnostic){
    const certification=await diagnostic.qualify(browser,settings.fixture);
    emit(certification);
    const confirmation=await input.next();
    if(!certification.verified||confirmation.done||JSON.parse(confirmation.value).ready!==true)return;
  }
  const page=await browser.newPage({viewport:{width:1080,height:1920}});
  let scriptErrors=0, external=0;
  page.on('pageerror',()=>scriptErrors++);
  await page.route('**/*',route=>{external++;return route.abort();});
  try{
    await page.setContent('<!doctype html><style>body{margin:0}</style><video id="avatar" muted autoplay playsinline></video>');
    if(diagnostic)await page.addScriptTag({content:'window.cardStreamGuard='+diagnostic.streamGuard.toString()});
    if(settings.gap?.meter===true){
      if(settings.server||settings.duration!==18)throw Error('Direct lab only');
      await require('./rtc_meter_lab.cjs').install(page,settings.gap);
    }else if(settings.gap)await require('./rtc_gap_client.cjs').install(page,settings.gap);
    if(settings.notice)await require('./rtc_notice_lab.cjs').install(page,settings.notice);
    if(settings.speech)await require('./rtc_speech_tap.cjs').install(page);
    await page.evaluate(observeDisplay);
    await page.addScriptTag({content:sampleClock.toString()});
    const offer=await page.evaluate(async s=>{
      const pc=window.pc=new RTCPeerConnection({
        iceServers:s.server?[s.server]:[],
        iceTransportPolicy:s.server?'relay':'all',bundlePolicy:'max-bundle'});
      const v=document.querySelector('video'), stream=v.srcObject=new MediaStream();
      pc.ontrack=e=>{
        stream.addTrack(e.track);
        window.gapLab?.attach(pc,e.receiver);
        if(s.speech)window.speechTap.attach(e);
      };
      for(const kind of ['audio','video'])pc.addTransceiver(kind,{direction:'recvonly'});
      sampleClock(()=>window.pc);
      const ready=new Promise(resolve=>pc.addEventListener('icegatheringstatechange',()=>{
        if(pc.iceGatheringState==='complete')resolve();
      }));
      await pc.setLocalDescription(await pc.createOffer());
      await Promise.race([ready,new Promise(resolve=>setTimeout(resolve,4200))]);
      const lines=pc.localDescription.sdp.split(/\r\n/);
      const ice=lines.filter(l=>l.startsWith('a=candidate:'));
      return {sdp:lines.filter(l=>!l.startsWith('a=candidate:')&&l!=='a=end-of-candidates').join('\r\n'),
        allocated:ice.some(l=>l.includes(' typ relay ')), type:'offer'};
    },settings);
    emit(offer);
    const next=await input.next();
    if(next.done)throw Error('no answer');
    const answer=JSON.parse(next.value);
    const ice=answer.sdp.split(/\r?\n/).filter(l=>l.startsWith('a=candidate:'));
    if(!ice.length||ice.some(l=>l.split(' ')[4]!=='127.0.0.1'))throw Error('answer');
    await page.evaluate(async ans=>{
      const v=document.querySelector('video');
      window.obs={start:performance.now(), first:null,frames:[],errors:0};
      const tick=(now,m)=>{
        const obs=window.obs;
        if(!obs.first)obs.first=performance.now();
        window.gapLab?.frame(m);
        const r=x=>Number.isFinite(x)?Math.round(x*10)/10:null;
        if(obs.frames.length<12000){
          obs.frames.push([m.presentedFrames,Math.round(m.presentationTime),r(m.expectedDisplayTime),
            r(m.receiveTime),r(m.processingDuration*1000),r(performance.now())]);
        }else obs.errors++;
        v.requestVideoFrameCallback(tick);
      };
      v.requestVideoFrameCallback(tick);
      await window.pc.setRemoteDescription(ans);
    },answer);
    await page.waitForFunction('window.obs.first!==null',null,{timeout:12000});
    if(settings.notice)await page.evaluate(n=>window.beginNotice(n),settings.notice);
    const samples=[await page.evaluate(sampleStats)];
    emit({path:samples[0]});
    for(let i=1;i<=settings.duration;i++){
      await page.evaluate(i=>new Promise(res=>setTimeout(res,Math.max(0,obs.first+i*1000-performance.now()))),i);
      const sample=await page.evaluate(sampleStats);
      samples.push(sample);
      emit({path:sample});
    }
    const result=await page.evaluate(()=>{
      const v=document.querySelector('video');
      const trace=window.readTrialDisplay();
      const status=pc.connectionState;
      const {totalVideoFrames,droppedVideoFrames}=v.getVideoPlaybackQuality();
      const data={trace,clock:window.mediaClock,frames:obs.frames,status,
         totalVideoFrames,droppedVideoFrames,firstMs:Math.round(obs.first-obs.start),
         errors:obs.errors,hidden:document.hidden};
      if(window.finishNotice)data.notice=window.finishNotice();
      return data;
    });
    if(settings.speech)await page.evaluate(()=>window.speechTap.freeze());
    if(diagnostic)result.codecSample=await diagnostic.readCodec(page);
    emit({result:{...result,scriptErrors,external,samples,browser:browser.version()}});
    await input.next();
    await page.evaluate(()=>{window.gapLab?.close?.();window.pc.close();});
    // Perform the expensive comparison only after both peers close.
    if(settings.speech)emit({decoded:await page.evaluate(()=>window.speechTap.finish())});
  }finally{await page.close();}
}

async function main(){
  const {chromium}=require('playwright');
  const lines=readline.createInterface({input:process.stdin,crlfDelay:Infinity});
  const input=lines[Symbol.asyncIterator]();
  const settings=JSON.parse((await input.next()).value);
  const browser=await chromium.launch({channel:'msedge',headless:true,args:[
    '--allow-loopback-in-peer-connection','--disable-background-networking','--no-first-run',
    '--mute-audio','--autoplay-policy=no-user-gesture-required']});
  try{await trial(browser,settings,input);}
  finally{await browser.close();lines.close();}
}
if(require.main===module)main().catch(e=>{
  emit({error:e.name==='TimeoutError'?'ice_or_media_timeout':'browser_error'});
  process.exitCode=1;
});
module.exports={check};
