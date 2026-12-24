'use strict';
const portByMode=new Map(Object.entries({
  weak:19485,tcp_probe:19486,weak_probe:19487,rate_only:19490,stall_only:19491,
  calibrated:19492,calibrated_rate:19493
}));
function scenarioFor(mode){
  if(portByMode.has(mode))return 'relay_tcp';
  // Keep the legacy ICE trial separate from the voice runner's "direct".
  if(['direct','fallback','media_failure'].includes(mode))return 'basic';
  if(mode==='barge')return 'direct';
  return mode;
}
// Only install on the disposable test page. Redirect TCP solely when the
// approved TURN origin matches, leaving TLS and other destinations alone.
async function instrument(p,mode){
   if(portByMode.has(mode))await p.addInitScript(port=>{
    const Peer=window.RTCPeerConnection;
    window.RTCPeerConnection=class extends Peer{
     constructor(config){
      const iceServers=config.iceServers.flatMap(s=>{
       const urls=[].concat(s.urls).filter(u=>u==='turn:192.0.2.94:6478?transport=tcp');
       return urls.length?[{...s,urls:['turn:127.0.0.1:'+port+'?transport=tcp']}]:[];
      });
      if(!iceServers.length)throw Error('No matching TURN origin for shaping');
      super({...config,iceServers,iceTransportPolicy:'relay'});
     }
    };
   },portByMode.get(mode));
   const maxFrames=mode==='extended'?400000:['standby','soak'].includes(mode)?40000:12000;
   await p.addInitScript(limit=>{
    window.trialFrames=[];
    window.trialFrameOverflow=0;
    document.addEventListener('DOMContentLoaded',()=>{
     const v=document.querySelector('#avatar');if(!v)return;
     const tick=(_,m)=>{
      if(trialFrames.length<limit)trialFrames.push([m.presentedFrames,Math.round(m.presentationTime),Math.round(m.receiveTime),Math.round(m.processingDuration*1000),Math.round(m.expectedDisplayTime)]);
      else window.trialFrameOverflow++;
      v.requestVideoFrameCallback(tick);
     };v.requestVideoFrameCallback(tick);
    });
   },maxFrames);
   if(scenarioFor(mode)==='relay_tcp'){
    const goto=p.goto.bind(p);
    p.goto=(url,...args)=>goto(url+'?rtc_route=tcp',...args);
   }
   if(['direct','fallback','media_failure'].includes(mode))await exerciseFallback(p,mode==='media_failure');
}
// Browser-only fault injection. Reject the first two offers before any
// signaling, then require real TCP playback followed by autonomous UDP recovery.
async function exerciseFallback(page,connectedFailure=false){
  await page.addInitScript(failAfterConnect=>{
    const Peer=window.RTCPeerConnection;
    // The fault injector shadows connectionState for one synchronous event.
    // The real close may happen inside that event, before the shadow is removed.
    const nativeState=Object.getOwnPropertyDescriptor(Peer.prototype,'connectionState')?.get;
    window.trialEvents=[];
    const fetchOffer=window.fetch.bind(window);
    window.fetch=async (url,...args)=>{
      if(url!=='/api/offer')return fetchOffer(url,...args);
      const e=trialEvents.at(-1);
      e.offerMs=Math.round(performance.now());
      const lines=JSON.parse(args[0].body).sdp.split(/\r?\n/).filter(l=>l.startsWith('a=candidate:'));
      e.mdns=lines.filter(l=>/\.local\.? /i.test(l)).length;
      e.srflx=lines.filter(l=>l.includes(' typ srflx')).length;
      const response=await fetchOffer(url,...args);
      e.answerMs=Math.round(performance.now());
      return response;
    };
    window.RTCPeerConnection=class extends Peer {
      async setLocalDescription(desc){
        const policy=this.getConfiguration();
        const list=policy.iceServers.flatMap(s=>[].concat(s.urls));
        const tier=policy.iceTransportPolicy!=='relay'?1:
          list.some(u=>u.includes('transport=udp'))?2:3;
        const probe=this.getTransceivers().length===1;
        const event={tier,probe,ms:Math.round(performance.now())};
        trialEvents.push(event);
        const close=this.close.bind(this);
        this.close=()=>{
          const result=close();
          const state=nativeState?nativeState.call(this):this.connectionState;
          if(state==='closed')event.closedMs??=Math.round(performance.now());
          return result;
        };
        if(!failAfterConnect&&trialEvents.length<=2){
          event.injected=true;
          throw new DOMException('Synthetic negotiation failure','OperationError');
        }
        this.addEventListener('icecandidate',({candidate:c})=>{
          if(c?.protocol==='udp'&&c.type==='srflx')event.reflexiveMs??=Math.round(performance.now());
        });
        this.addEventListener('connectionstatechange',async()=>{
          if(this.connectionState!=='connected')return;
          const stats=await this.getStats();
          const transport=[...stats.values()].find(r=>r.type==='transport'&&r.selectedCandidatePairId);
          const local=stats.get(stats.get(transport?.selectedCandidatePairId)?.localCandidateId);
          event.selected=local?.candidateType==='relay'?local.relayProtocol:local?.candidateType;
          event.readyMs=Math.round(performance.now());
          document.querySelector('#avatar')?.requestVideoFrameCallback(()=>{
            if(qwenDemo.pc===this && this.connectionState==='connected')
              event.frameMs??=Math.round(performance.now());
          });
        });
        return super.setLocalDescription(desc);
      }
    };
  },connectedFailure);
  const goto=page.goto.bind(page);
  page.goto=async(...args)=>{
    const result=await goto(...args);
    if(connectedFailure){
      await page.waitForFunction(()=>trialEvents[0]?.selected==='prflx'&&trialEvents[0]?.frameMs&&
        qwenDemo.ready&&qwenDemo.listening&&qwenDemo.wakeState==='waiting',null,{timeout:40000});
      // A controlled peer-state event only. No host routes or NICs are changed.
      await page.evaluate(()=>{
        const peer=qwenDemo.pc;
        trialEvents[0].failureMs=Math.round(performance.now());
        Object.defineProperty(peer,'connectionState',{value:'failed',configurable:true});
        try{peer.dispatchEvent(new Event('connectionstatechange'));}
        finally{delete peer.connectionState;}
      });
      await page.waitForFunction(()=>trialEvents[0]?.closedMs &&
        trialEvents.some(r=>r.tier===2&&r.selected==='udp'&&r.frameMs&&r.closedMs) &&
        trialEvents.some((r,i)=>i>0&&r.tier===1&&!r.probe&&r.selected==='prflx'&&r.frameMs) &&
        qwenDemo.ready&&qwenDemo.listening&&qwenDemo.wakeState==='waiting',null,{timeout:115000});
      return result;
    }
    await page.waitForFunction(()=>trialEvents.some(r=>r.selected==='tcp'&&r.frameMs&&r.closedMs) &&
      trialEvents.some(r=>r.tier===1&&!r.probe&&r.selected==='prflx'&&r.frameMs) &&
      qwenDemo.ready&&qwenDemo.listening&&qwenDemo.wakeState==='waiting',null,{timeout:115000});
    return result;
  };
}

// Invoke only after the benchmark result is fixed. A late first sound
// is still a failed wake. Never extend the ordinary comparison window.
async function lateWake(page) {
  return page.evaluate(async () => {
    const play=window.checks?.findLast(e=>e.type==='playing');
    const end=window.checks?.findLast(e=>e.type==='playback_done');
    const sample=play?.wakeSample;
    if(!sample || !end || end.at<play.at || !(sample.countAtCheck<2))return [];
    const pc=window.qwenDemo.pc;
    const timeline=[];
    for(let i=0;i<=40;i++){
      if(!pc||pc!==window.qwenDemo.pc||window.checks.findLast(e=>
        ['playing','interrupted','close'].includes(e.type))!==play)break;
      const rows=await pc.getStats().catch(()=>null);
      if(!rows)break;
      const a=[...rows.values()].find(s=>s.type==='inbound-rtp'&&s.kind==='audio');
      timeline.push({sincePlay:Math.round(performance.now()-play.at),
        sinceDone:Math.round(performance.now()-end.at),audible:play.audible,
        firstMs:sample.firstMs,secondMs:sample.secondMs,
        meterRunning:window.qwenDemo.mic?.context?.state==='running',
        packets:a?.packetsReceived,lost:a?.packetsLost,concealed:a?.concealedSamples,
        energy:a?.totalAudioEnergy,bufferSeconds:a?.jitterBufferDelay,
        emitted:a?.jitterBufferEmittedCount});
      if(i<40)await new Promise(resolve=>setTimeout(resolve,100));
    }
    return timeline;
  });
}

// The caller owns the idle-session guard, TLS pin and disposable browser.
// Pass the preparation result of peizong_voice_test.prepare and the session health.
async function runTrial({browser,run,mode,health,release,collect,observeLate=false}) {
  if(!portByMode.has(mode)&&!['ordinary','reconnect','relay','relay_tcp','direct','fallback','media_failure',
    'barge','edge','dialogue','phrases','stops','busy','long','onset','gap800','gap1000','gap1200',
    'idle','standby','soak','extended'].includes(mode))
    throw Error('Unknown B3 test');
  if(!/^[a-f0-9]{12}$/.test(release)||health.release_id!==release||
     health.model!=='qwen-audio-3.1-realtime-flash'||health.avatar_id!=='peizong'||
     health.session_present!==false||health.rtc_connected!==false||health.render_error)
    throw Error('Expected idle Flash validation instance');
  const wrapper={newPage:async options=>{
    const page=await browser.newPage(options);
    const close=page.close.bind(page);
    try{
      await instrument(page,mode);
      page.close=async(...args)=>{
        try{
          const follow=portByMode.has(mode)&&(mode!=='weak'||observeLate);
          const late=follow?await lateWake(page):[];
          const data=await page.evaluate(()=>({frames:window.trialFrames,events:window.trialEvents,
            overflow:window.trialFrameOverflow}));
          const wakes=await page.evaluate(()=>window.probe?.wakeTrace||[]);
          await collect({...data,late,wakes});
        }finally{await close(...args);}
      };
      return page;
    }catch(error){await close();throw error;}
  }};
  return run(wrapper,'https://127.0.0.1:6445',scenarioFor(mode));
}

// Also called on a failed wake, before closing its peer. This is a sample,
// not proof of route stability throughout the session.
async function selectedRoute(page){
  return page.evaluate(async()=>{
    const pc=window.qwenDemo?.pc;
    if(!pc)return null;
    const report=await pc.getStats();
    if(pc!==window.qwenDemo?.pc)return null;
    const t=[...report.values()].find(s=>s.type==='transport'&&s.selectedCandidatePairId);
    const pair=report.get(t?.selectedCandidatePairId);
    const local=report.get(pair?.localCandidateId),remote=report.get(pair?.remoteCandidateId);
    if(!local||!remote)return null;
    return {route:local.candidateType,protocol:local.protocol,relay:local.relayProtocol,
      peerPort:remote.port,localRelayPort:local.candidateType==='relay'?local.port:undefined};
  });
}

// Only label the audio criterion. Transport or content checks can fail separately.
function wakeVerdict(sample,tail=[]){
  if(!Number.isInteger(sample?.countAtCheck)||sample.countAtCheck<0||
     !Number.isFinite(sample.doneMs)||!Number.isFinite(sample.checkedMs))return 'unmeasured';
  if(sample.countAtCheck>=2)return 'on_time';
  if(tail.some(row=>row.audible>=2))return 'late';
  if(tail.length!==41||tail.some(row=>!row.meterRunning||!Number.isFinite(row.packets)))
    return 'incomplete';
  return tail.at(-1).audible===1?'one_sample':'no_sound_observed';
}

module.exports={instrument,lateWake,runTrial,wakeVerdict,scenarioFor,selectedRoute};
