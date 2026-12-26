// Connection policy only. State belongs to one peer, never to an avatar name.
(function(root){
'use strict';
// Keep the three ICE policies local to this page. Never derive UDP from a TLS URL.
function tiers(config){
  const select=accept=>(config.iceServers||[]).flatMap(server=>{
    const urls=[].concat(server.urls).filter(u=>typeof u==='string'&&accept(u));
    return urls.length?[{...server,urls}]:[];
  });
  const stun=select(u=>/^stun:/i.test(u));
  const udp=select(u=>/^turn:/i.test(u)&&!/[?&]transport=tcp/i.test(u));
  const tcp=select(u=>/^turns:/i.test(u)||(/^turn:/i.test(u)&&/[?&]transport=tcp/i.test(u)));
  const relay=iceServers=>({...config,iceTransportPolicy:'relay',iceServers});
  return [{...config,iceServers:stun,iceTransportPolicy:'all'},
          udp.length?relay(udp):null,tcp.length?relay(tcp):null];
}

// The validation operator sets the explicit local receipt only after the
// same browser has decoded the 4.2 fixture. Never infer 4.2 from an SDP 3.1.
async function mainApproval(trial,attempt,location,platform=globalThis){
  if(!trial || trial!==6800 || attempt!==0 || location?.origin!=='https://127.0.0.1:6445' ||
     new URLSearchParams(location.search).get('rtc_main')!=='verified' || !platform.isSecureContext ||
     typeof platform.VideoDecoder?.isConfigSupported!=='function')return false;
  let timer;
  try{
    const config={codec:'avc1.4d002a',codedWidth:1080,codedHeight:1920,optimizeForLatency:true};
    const result=await Promise.race([
      platform.VideoDecoder.isConfigSupported(config),
      new Promise(resolve=>{timer=setTimeout(()=>resolve(null),180);})
    ]);
    return result?.supported===true;
  }catch{return false;}
  finally{clearTimeout(timer);}
}

// Only an acknowledged, planned switch may bypass the existing backoff.
// No health polling, no parallel offer, no user or session identifier in the frame.
function requestStandbyRelease(ws,ready){
  let settled=false;
  function finish(ack){
    if(settled)return;
    settled=true;
    ws.onclose=null;
    if(!ack){try{ws.close();}catch{}}
    else ready();
  }
  if(ws.readyState===1){
    ws.onclose=e=>finish(e?.wasClean===true&&e.code===4012);
    try{ws.send(JSON.stringify({type:'release_standby'}));}
    catch{finish(false);}
  }else finish(false);
  return ()=>finish(false);
}
// Observe one peer only, after it first becomes healthy. The existing
// handshake bounds initial connection and handles immediate failures.
function peerDeadline(pc,current,timeout,stable){
  let started=false,closed=false,outage=null,health=null;
  function close(){
    closed=true;
    clearTimeout(outage);clearTimeout(health);
    outage=health=null;
  }
  function observe(){
    if(closed)return;
    if(!current()){close();return;}
    if(pc.connectionState==='connected'){
      if(started && outage===null)return;
      started=true;
      clearTimeout(outage);outage=null;
      const ticket=health=setTimeout(()=>{
        if(closed||ticket!==health||!current()||pc.connectionState!=='connected')return;
        health=null;stable();
      },20000);
    }else if((started||pc.connectionState==='disconnected') && outage===null){
      clearTimeout(health);health=null;
      // A transition between non-connected states cannot extend this timer.
      const ticket=outage=setTimeout(()=>{
        if(closed||ticket!==outage||!current())return;
        if(pc.connectionState==='connected'){observe();return;}
        close();timeout();
      },6000);
    }
  }
  return {observe,close};
}

function routeController(){
  let tier=0, peer=null, pinned=false, lastProbe=-Infinity, lastSwitch=-Infinity;
  let successes=0, probing=false, lastTarget=null, generation=0;
  function choose(config,attempt,control,route,recoveredRelay=false){
    const policies=tiers(config);
    pinned=!!route;
    if(route && !['tcp','udp','direct'].includes(route))throw Error('Unknown RTC route');
    if(pinned)tier={direct:0,udp:1,tcp:2}[route];
    else if(recoveredRelay===true && attempt===1 && control && tier===2)tier=policies[1]?1:2;
    else if(!attempt||control)tier=0;
    else tier=Math.min(2,tier+1);
    if(!policies[tier]&&!pinned)tier=policies[2]?2:policies[1]?1:0;
    if(!policies[tier])throw Error('Requested media route unavailable');
    return policies[tier];
  }
  function attach(pc,now){
    generation++;peer=pc;successes=0;lastTarget=null;lastProbe=now;
  }
  async function check(pc,now,eligible,probe,upgrade,probeRelay=null){
    if(pc!==peer||pinned||!tier||probing||now-lastProbe<30000||
       now-lastSwitch<120000||!eligible())return;
    if(probeRelay && now-lastProbe>60000)successes=0;
    const own=generation;
    lastProbe=now;probing=true;
    try{
      let next=null;
      try{if(await probe())next=0;}
      catch(error){if(!probeRelay)throw error;}
      if(pc!==peer||own!==generation)return;
      if(!eligible()){if(probeRelay)successes=0;return;}
      // A binding response and a relay allocation are different signals.
      // Never use one vote of each to tear down the current connection.
      if(next===null && tier===2 && probeRelay){
        next=(await probeRelay())?1:null;
        if(pc!==peer||own!==generation)return;
        if(!eligible()){successes=0;return;}
      }
      successes=next===null?0:next===lastTarget?successes+1:1;
      lastTarget=next;
      if(successes>=2){
        successes=0;lastSwitch=now;upgrade(next);
      }
    }catch{if(pc===peer&&own===generation)successes=0;}
    finally{probing=false;}
  }
  return {choose,attach,check,get tier(){return tier;}};
}

// The deadline covers offer creation, description and candidate gathering.
// A browser promise may never settle. Do not strand an allocation or the
// route controller's in-flight flag when the application peer is healthy.
async function candidateProbe(policy,accept){
  const deadline=performance.now()+2500;
  const pc=new RTCPeerConnection({...policy,iceCandidatePoolSize:0});
  let timer,done=false;
  try{
    if(performance.now()>=deadline)return false;
    pc.addTransceiver('audio',{direction:'recvonly'});
    const remaining=Math.ceil(deadline-performance.now());
    if(remaining<=0)return false;
    return await new Promise(resolve=>{
      let described=false,seen;
      const finish=result=>{
        if(done)return;
        done=true;
        resolve(result && performance.now()<deadline);
      };
      timer=setTimeout(()=>finish(false),remaining);
      pc.onicecandidate=({candidate})=>{
        if(done||seen!==undefined)return;
        if(!candidate)seen=false;
        else if(accept(candidate))seen=true;
        if(described&&seen!==undefined)finish(seen);
      };
      pc.createOffer()
        .then(offer=>{
          if(done||performance.now()>=deadline)return finish(false);
          return pc.setLocalDescription(offer);
        })
        .then(()=>{
          described=true;
          if(seen!==undefined)finish(seen);
        },()=>finish(false));
    });
  }finally{
    done=true;
    clearTimeout(timer);
    pc.onicecandidate=null;
    pc.close();
  }
}

// Only a disposable allocation with explicit UDP URLs can vote for TURN/UDP.
async function probeUdpRelay(config){
  const policy=tiers(config)[1];
  if(!policy)return false;
  policy.iceServers=policy.iceServers.flatMap(server=>{
    const urls=server.urls.filter(u=>/^turn:[^?]+\?transport=udp$/i.test(u));
    return urls.length?[{...server,urls}]:[];
  });
  if(!policy.iceServers.length)return false;
  return candidateProbe(policy,c=>c.type==='relay' && c.protocol==='udp' &&
    (c.relayProtocol==null || c.relayProtocol==='udp'));
}

// A STUN response proves UDP reachability to this server, not a working
// media pair. Only re-elect at standby, keeping the bounded fallback below.
async function probeUdp(config){
  const policy=tiers(config)[0];
  if(!policy.iceServers.length)return false;
  return candidateProbe(policy,c=>c.protocol==='udp'&&c.type==='srflx');
}

function routeAttempt(attempt,enabled,controlOnly,route){
  // A control socket can close while media is healthy. Keep both ICE paths
  // on the first retry only. Never reset the actual reconnect counter.
  return enabled===true && controlOnly && !route && attempt===1 ? 0 : attempt;
}
function mediaRoute(config,attempt,route,firefox,preferUdpRelay=false){
  // Never substitute a plaintext endpoint for TURN over TLS. Keep ordinary routing by default.
  // A failed media connection gets one UDP relay attempt. Subsequent
  // attempts retain the complete original fallback (including TLS-only).
  const udpFallback=preferUdpRelay===true && attempt===1 && !route;
  if(((!attempt&&route==='udp')||udpFallback)&&Array.isArray(config.iceServers)){
    const iceServers=config.iceServers.flatMap(server=>{
      const urls=[].concat(server.urls).filter(u=>typeof u==='string'&&/^turn:/i.test(u))
        .map(u=>u.replace('transport=tcp','transport=udp'));
      return urls.length?[{...server,urls:[...new Set(urls)]}]:[];
    });
    if(iceServers.length){
      const policy={...config,iceServers,iceTransportPolicy:'relay'};
      if(udpFallback && policy.bundlePolicy==='max-bundle')delete policy.bundlePolicy;
      return policy;
    }
  }
  const result={...config,iceTransportPolicy:attempt?'relay':'all'};
  // Keep the previous full relay retry if this browser cannot use one transport.
  if(attempt && result.bundlePolicy==='max-bundle')delete result.bundlePolicy;
  if(firefox&&Array.isArray(config.iceServers)){
    result.iceServers=config.iceServers.map(server=>{
      const urls=Array.isArray(server.urls)?server.urls:[server.urls];
      return {...server,urls:[...new Set(urls.flatMap(u=>typeof u==='string'&&u.startsWith('turn:')&&u.includes('transport=tcp')?[u.replace('transport=tcp','transport=udp'),u]:[u]))]};
    });
  }
  return result;
}
function waitForCandidates(pc,retry,relayOnly=false){
  return new Promise((resolve,reject)=>{
    let deadline,early;
    const finish=()=>{
      clearTimeout(deadline);clearTimeout(early);
      pc.removeEventListener('icecandidate',candidate);
      pc.removeEventListener('icegatheringstatechange',check);
      if(pc.localDescription?.sdp?.includes('a=candidate:'))resolve();
      else reject(Error('音视频候选收集超时'));
    };
    const candidate=e=>{if(e.candidate===null)finish();else check();};
    const check=()=>{
      if(pc.iceGatheringState==='complete')return finish();
      // Only shorten the first attempt when both direct and fallback routes exist.
      if(relayOnly && early===null && / typ relay\b/.test(pc.localDescription?.sdp||''))return finish();
      if(!retry&&early===null){
        const sdp=pc.localDescription?.sdp||'';
        if(/^a=candidate:\S+ 1 udp .* typ srflx\b/im.test(sdp)&&
           /^a=candidate:\S+ 1 udp .* typ relay\b/im.test(sdp))finish();
      }
    };
    deadline=setTimeout(finish,retry?12000:8000);
    if(!retry||relayOnly)early=setTimeout(()=>{early=null;check();},relayOnly?400:200);
    pc.addEventListener('icecandidate',candidate);
    pc.addEventListener('icegatheringstatechange',check);
    check();
  });
}
  // A connected peer can continue receiving complete frames indefinitely
  // while decoding none. freezeCount alone only changes once video resumes.
  function recoveryPlan(fast=false){
    let stalled=0,reboundAt=null,lastReconnect=-Infinity;
    function reset(){stalled=0;reboundAt=null;}
    function observe(row,now,idle,retryAfter=-Infinity){
      if(!row||!Number.isFinite(row.framesDecoded)||!Number.isFinite(row.window_ms)||
         row.window_ms<500||row.window_ms>1800){
        reset();return;
      }
      row.can_refresh=1;
      if(row.framesDecoded>0&&row.presented_fps!==0){reset();return;}
      stalled+=row.window_ms;
      row.stall_ms=stalled;
      // Never replace a playing stream in the middle of a turn. The
      // sender can still refresh video independently during speech.
      if(!idle)return;
      if(reboundAt===null&&stalled>=(fast?2400:3900)){
        reboundAt=stalled;row.recover_stream=1;
      }else if(reboundAt!==null&&stalled-reboundAt>=(fast?1900:2900)&&now-lastReconnect>=60000&&now>=retryAfter){
        lastReconnect=now;row.reconnect_idle=1;
      }
    }
    return {reset,observe};
  }

  function idle(demo){
    return !(demo.userSpeaking||demo.speaking||demo.coordinating||demo.thinking||
      demo.wakeState==='checking'||(demo.mic&&demo.micDb>=(demo.settings?.listen_db_threshold??-40)));
  }


const pairs=new WeakMap();
function bindReceiver(pc, receiver, target,adaptive=false,tcpBuffer=''){
  if(!receiver || ![60,90].includes(target))return;
  const kind=receiver.track?.kind;
  if(kind!=='audio' && kind!=='video')return;
  let pair=pairs.get(pc);
  if(!pair){pair={};pairs.set(pc,pair);}
  pair[kind]=receiver;
  if(!pair.video || !pair.audio)return;
  pair.active=false;
  pair.high=pair.quiet=pair.relief=pair.slowTcp=0;
  if(setPair(pair,target)){
    pair.target=target;
    pair.active=adaptive===true && target===60;
    pair.tcpBuffer=tcpBuffer;
  }
}
function setPair(pair,target){
  const tracks=[pair.audio,pair.video];
  if(!tracks.every(r=>'jitterBufferTarget' in r))return;
  let prior;
  try{
    prior=tracks.map(r=>r.jitterBufferTarget);
    for(const r of tracks)r.jitterBufferTarget=target;
    if(tracks.some(r=>r.jitterBufferTarget!==target))throw Error('Receiver ignored buffer target');
    return true;
  }catch{
    if(prior)tracks.forEach((r,i)=>{try{r.jitterBufferTarget=prior[i];}catch{}});
  }
}
function receiverHint(pc){
  const pair=pairs.get(pc);
  if(!pair?.active)return;
  try{
    const v=pair.video.jitterBufferTarget;
    if([60,90,120,240].includes(v)&&v===pair.audio.jitterBufferTarget)return v;
  }catch{}
}
function observeBuffer(pc,row,quiet,graded=false,udpBurst=false){
  const pair=pairs.get(pc);
  if(!pair?.active)return;
  // Missing observations, rebinding, and track changes break both streaks.
  // Leave the negotiated targets and any external override untouched.
  if(!row||!Number.isFinite(row.window_ms)||row.window_ms<500||row.window_ms>1800||!(row.framesDecoded>0)){
    pair.high=pair.quiet=pair.relief=pair.slowTcp=0;
    return;
  }
  const impaired=row.freezeCount>0 || row.video_lost>0 || row.audio_lost>0 ||
    row.rtt_ms>=180 || (row.receive_gap_ms>=140 && row.present_gap_ms>=100);
  pair.high=impaired?pair.high+1:0;
  pair.quiet=impaired?0:pair.quiet+1;
  // Wait for a pause between turns before changing either hint. A single
  // delayed callback never raises latency and an external override wins.
  let next=pair.high>=2?120:pair.quiet>=6?60:
    graded && pair.target===60 && (row.freezeCount>0||row.receive_gap_ms>=200)?90:pair.target;
  // Offline comparison only. Require a large receive gap and a corresponding
  // presentation pause on UDP. Do not react to simple render jitter.
  if(udpBurst===true && graded && (row.route_id===1 || row.route_id===2) &&
     row.video_lost===0 && row.audio_lost===0 &&
     Number.isFinite(row.receive_gap_ms) && row.receive_gap_ms>=220 &&
     Number.isFinite(row.present_gap_ms) && row.present_gap_ms>=120 &&
     Number.isFinite(row.audio_buffer_ms) && Number.isFinite(row.video_buffer_ms) &&
     row.audio_buffer_ms>=120 && row.video_buffer_ms>=0 && row.video_buffer_ms<90 &&
     row.audio_buffer_ms-row.video_buffer_ms>=60)next=120;
  if(row.route_id===3){
    const queued=Math.max(row.audio_buffer_ms??0,row.video_buffer_ms??0);
    // The hint is a floor. Raising it cannot drain an already long queue.
    if(pair.tcpBuffer==='fixed')next=60;
    if(pair.tcpBuffer==='hold' && queued>=150 && next>pair.target){
      next=pair.target;
      row.playout_held=1;
    }
  }
  if(pair.tcpBuffer==='align'){
    // Jitter-buffer delays are per-stream averages, not a measured lip sync
    // offset. Never shift only one track, or add a floor above queued audio.
    const tcp=row.route_id===3, a=row.audio_buffer_ms, v=row.video_buffer_ms;
    const measured=Number.isFinite(a)&&Number.isFinite(v)&&a>=0&&v>=0;
    pair.slowTcp=tcp&&row.rtt_ms>=180&&measured?pair.slowTcp+1:0;
    const allowed=pair.slowTcp>=2 && a>=320 && v<=260 && a-v>=100;
    pair.relief=tcp&&measured&&a>=260&&v<a&&row.rtt_ms>=140?0:pair.relief+1;
    row.playout_align=1;
    row.playout_eligible=+allowed;
    if(allowed)next=240;
    else if(pair.target===240){
      next=tcp&&pair.relief<2?240:(tcp&&pair.high>=2?120:60);
    }
    try{
      if([pair.audio,pair.video].some(r=>r.jitterBufferTarget!==pair.target)){
        pair.active=false;
        return;
      }
    }catch{pair.active=false;return;}
  }
  if(quiet && next!==pair.target){
    try{
      if([pair.audio,pair.video].some(r=>r.jitterBufferTarget!==pair.target)||
          !setPair(pair,next)){pair.active=false;return;}
      pair.target=next;
    }catch{pair.active=false;return;}
  }
  row.playout_target_ms=pair.target;
}
function frameStats(){
  let present,receive,number,peak=0,network=0,decode=0,skipped=0,hasArrival=false;
  return {
    observe(meta){
      const {presentedFrames:n,presentationTime:p,receiveTime:r,processingDuration:d}=meta;
      if(n>number){
        skipped+=n-number-1;
        if(Number.isFinite(p-present))peak=Math.max(peak,p-present);
        if(Number.isFinite(receive)&&receive>=0&&Number.isFinite(r)&&r>=receive){
          hasArrival=true;
          network=Math.max(network,r-receive);
        }
      }
      if(Number.isFinite(d))decode=Math.max(decode,d*1000);
      number=n;present=p;receive=r;
    },
    get hasReceiveGap(){return hasArrival;},
    reset(){
      present=receive=number=undefined;
      peak=network=decode=skipped=0;hasArrival=false;
    },
    read(){
      const out={callback_skips:skipped,present_gap_ms:Math.round(peak),
        receive_gap_ms:Math.round(network),decode_peak_ms:Math.round(decode)};
      peak=network=decode=skipped=0;hasArrival=false;
      return out;
    }
  };
}
// Trial only. Two fresh, identical selections on a connected bundled transport.
// Never infer a relay protocol from a TURN URL, the request, or an old peer.
function initialSelection(stats){
  const list=[];
  stats.forEach(r=>{if(r.type==='transport')list.push(r);});
  if(list.length!==1)return null;
  const tr=list[0];
  if(tr.dtlsState!=='connected'||!tr.id||!tr.selectedCandidatePairId)return null;
  const pair=stats.get(tr.selectedCandidatePairId);
  if(pair?.type!=='candidate-pair'||pair.id!==tr.selectedCandidatePairId||
     pair.state!=='succeeded'||pair.nominated!==true||!pair.localCandidateId||!pair.remoteCandidateId||
     (pair.transportId&&pair.transportId!==tr.id))return null;
  const local=stats.get(pair.localCandidateId),remote=stats.get(pair.remoteCandidateId);
  if(local?.type!=='local-candidate'||remote?.type!=='remote-candidate'||
     local.id!==pair.localCandidateId||remote.id!==pair.remoteCandidateId||
     (local.transportId&&local.transportId!==tr.id)||(remote.transportId&&remote.transportId!==tr.id))return null;
  let route=0;
  if(local.candidateType==='relay'){
    if(local.relayProtocol==='udp')route=2;
    if(local.relayProtocol==='tcp'||local.relayProtocol==='tls')route=3;
  }else if(['host','srflx','prflx'].includes(local.candidateType)&&local.protocol==='udp'&&
           !local.relayProtocol&&['host','srflx','prflx'].includes(remote.candidateType))route=1;
  return route?[route,tr.id,pair.id,local.id,remote.id,local.relayProtocol]:null;
}

function initialReporter(pc,channel,session,owned,{now=()=>performance.now(),set=setTimeout,clear=clearTimeout}={}){
  let done=false,interrupted=false;
  async function onConnected(){
    const ready=()=>owned()&&pc.connectionState==='connected'&&channel.readyState===1&&
      channel.bufferedAmount<16384;
    if(done||!ready()||typeof session!=='string'||!session)return false;
    done=true;
    const start=now();
    let timedOut=false,limit,gap;
    const stop=new Promise(resolve=>{limit=set(()=>{timedOut=true;resolve(null);},500);});
    const active=()=>!timedOut&&!interrupted&&ready()&&now()>=start&&now()-start<500;
    const read=async()=>{
      const data=await Promise.race([pc.getStats(),stop]);
      return data&&active()?initialSelection(data):null;
    };
    try{
      const first=await read();
      if(!first)return false;
      await Promise.race([new Promise(resolve=>{gap=set(resolve,40);}),stop]);
      if(!active())return false;
      const second=await read();
      if(!second||first.some((v,i)=>v!==second[i])||!active())return false;
      channel.send(JSON.stringify({type:'initial_route',session,route:first[0]}));
      return true;
    }catch{return false;}
    finally{clear(limit);if(gap!=null)clear(gap);}
  }
  onConnected.interrupt=()=>{if(done)interrupted=true;};
  return onConnected;
}

const api={initialReporter,peerDeadline,mainApproval,requestStandbyRelease,routeController,probeUdp,probeUdpRelay,routeAttempt,mediaRoute,waitForCandidates,recoveryPlan,idle,bindReceiver,observeBuffer,receiverHint,frameStats};
if(typeof module==='object' && module.exports)module.exports=api;
else root.AvatarTransport=api;
})(globalThis);
