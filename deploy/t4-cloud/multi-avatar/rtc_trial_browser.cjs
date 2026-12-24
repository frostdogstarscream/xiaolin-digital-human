'use strict';
// Only install on the disposable test page. Redirect TCP solely when the
// approved TURN origin matches, leaving TLS and other destinations alone.
async function instrument(p,mode){
   if(['weak','tcp_probe','weak_probe'].includes(mode))await p.addInitScript(port=>{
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
   },{weak:19485,tcp_probe:19486,weak_probe:19487}[mode]);
   await p.addInitScript(()=>{
    window.trialFrames=[];
    document.addEventListener('DOMContentLoaded',()=>{
     const v=document.querySelector('#avatar');if(!v)return;
     const tick=(_,m)=>{
      if(trialFrames.length<12000)trialFrames.push([m.presentedFrames,Math.round(m.presentationTime),Math.round(m.receiveTime),Math.round(m.processingDuration*1000),Math.round(m.expectedDisplayTime)]);
      v.requestVideoFrameCallback(tick);
     };v.requestVideoFrameCallback(tick);
    });
   });
   if(['relay_tcp','weak','tcp_probe','weak_probe'].includes(mode)){
    const goto=p.goto.bind(p);
    p.goto=(url,...args)=>goto(url+'?rtc_route=tcp',...args);
   }
   if(mode==='direct')await exerciseFallback(p);
}
// Browser-only fault injection. Reject the first two offers before any
// signaling, then require real TCP playback followed by autonomous UDP recovery.
async function exerciseFallback(page){
  await page.addInitScript(()=>{
    const Peer=window.RTCPeerConnection;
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
        if(trialEvents.length<=2){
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
        });
        return super.setLocalDescription(desc);
      }
    };
  });
  const goto=page.goto.bind(page);
  page.goto=async(...args)=>{
    const result=await goto(...args);
    await page.waitForFunction(()=>trialEvents.some(r=>r.selected==='tcp') &&
      trialEvents.some(r=>r.tier===1&&!r.probe&&r.selected==='prflx') &&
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
    if(!play?.welcome || !end || play.audible>=2)return [];
    const timeline=[];
    for(let i=0;i<=40;i++){
      const rows=await window.qwenDemo.pc.getStats();
      const a=[...rows.values()].find(s=>s.type==='inbound-rtp'&&s.kind==='audio');
      timeline.push({sincePlay:Math.round(performance.now()-play.at),
        sinceDone:Math.round(performance.now()-end.at),audible:play.audible,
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
  if(!['ordinary','reconnect','relay','relay_tcp','weak','tcp_probe','weak_probe','direct'].includes(mode))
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
          const follow=['tcp_probe','weak_probe'].includes(mode)||(mode==='weak'&&observeLate);
          const late=follow?await lateWake(page):[];
          const data=await page.evaluate(()=>({frames:window.trialFrames,events:window.trialEvents}));
          await collect({...data,late});
        }finally{await close(...args);}
      };
      return page;
    }catch(error){await close();throw error;}
  }};
  const scenario=mode==='direct'?'basic':
    ['weak','tcp_probe','weak_probe'].includes(mode)?'relay_tcp':mode;
  return run(wrapper,'https://127.0.0.1:6445',scenario);
}

module.exports={instrument,lateWake,runTrial};
