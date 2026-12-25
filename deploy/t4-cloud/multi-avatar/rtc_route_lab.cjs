'use strict';
// One isolated page, no application, microphone, browser network requests or WAN ICE.
const readline=require('node:readline');
const path=require('node:path');
const fs=require('node:fs');
const {check}=require('./rtc_lab_receiver.cjs');
const emit=reply=>process.stdout.write(JSON.stringify(reply)+'\n');

function validate(message){
  const server=(s,kind)=>{
    if(!s)throw Error('missing loopback');
    check({server:s,duration:3});
    if(!s.urls.endsWith('?transport='+kind))throw Error('transport');
  };
  if(message.action==='choose'){
    server(message.udp,'udp');
    server(message.tcp,'tcp');
  }else if(message.action==='probe'){
    server(message.udp,'udp');
    if(message.stun!==null&&(!Number.isInteger(message.stun)||message.stun<1024||message.stun>65535))
      throw Error('stun');
  }else if(message.action==='answer'){
    const ice=message.sdp.split(/\r?\n/).filter(l=>l.startsWith('a=candidate:'));
    if(ice.length!==2||ice.some(l=>!/^a=candidate:\S+ 1 udp \d+ 127\.0\.0\.1 \d+ typ host(?: |$)/i.test(l)))
      throw Error('answer');
    const ports=ice.map(l=>Number(l.split(' ')[5]));
    if(ports[0]!==ports[1]||ports[0]<1024||ports[0]>65535)throw Error('bundle');
  }else if(!['end','start','quit','read'].includes(message.action))throw Error('action');
}

// Use the same controller for all peers in a scenario. Advance only the
// injected time argument. All ICE events, deadlines and media run in real time.
async function drive(m){
  const {AvatarTransport:api}=window;
  if(m.action==='start'){
    if(window.pc)throw Error('old peer');
    window.controller=api.routeController();
    window.promoted=null;
    window.time=0;
    return {ok:true};
  }
  const control=window.controller;
  if(m.action==='choose'){
    if(window.pc)throw Error('concurrent peer');
    const config={bundlePolicy:'max-bundle',iceServers:[m.udp,m.tcp]};
    const next=window.promoted;
    window.promoted=null;
    const attempt=next!==null?1:m.attempt;
    const policy=control.choose(config,attempt,m.control||next!==null,m.pin,next===1);
    const pc=window.pc=new RTCPeerConnection(policy);
    control.attach(pc,window.time);
    window.firstPair=null;
    const v=document.querySelector('video');
    v.srcObject=new MediaStream();
    window.mark={frames:0,first:null,last:null};
    pc.ontrack=e=>{if(window.pc===pc)v.srcObject.addTrack(e.track);};
    const tick=(_,meta)=>{
      if(window.pc!==pc)return;
      const state=window.mark;
      state.first??=performance.now();
      state.frames=meta.presentedFrames;state.last=performance.now();
      state.callback=v.requestVideoFrameCallback(tick);
    };
    window.mark.callback=v.requestVideoFrameCallback(tick);
    for(const kind of ['audio','video'])pc.addTransceiver(kind,{direction:'recvonly'});
    await pc.setLocalDescription(await pc.createOffer());
    await api.waitForCandidates(pc,!!attempt,policy.iceTransportPolicy==='relay');
    const lines=pc.localDescription.sdp.split(/\r?\n/);
    return {tier:control.tier,attempt,planned:next,policy:policy.iceTransportPolicy,
      relay:lines.some(l=>l.startsWith('a=candidate:')&&l.includes(' typ relay ')),
      sdp:lines.filter(l=>!l.startsWith('a=candidate:')&&l!=='a=end-of-candidates').join('\r\n')};
  }
  const pc=window.pc,mark=window.mark;
  if(m.action==='read'){
    // Closed categories only. A missing or ambiguous source is still fatal.
    // No identifiers, candidate addresses, raw reports or browser messages.
    const failure=code=>({error:'sample',code});
    if(!pc||!mark)return failure('peer');
    let data;
    try{data=await pc.getStats()}catch{return failure('stats')}
    const values=[...data.values()];
    const selected=values.find(x=>x.type==='transport'&&x.selectedCandidatePairId);
    if(!selected)return failure('transport');
    const pair=data.get(selected.selectedCandidatePairId);
    if(!pair)return failure('pair');
    const local=data.get(pair.localCandidateId),remote=data.get(pair.remoteCandidateId);
    if(!local)return failure('local');
    if(!remote)return failure('remote');
    window.firstPair??=pair.id;
    const result={status:pc.connectionState,at:Math.round(performance.now()-mark.start),
      frames:mark.frames,samePair:window.firstPair===pair.id,dtls:selected.dtlsState,nominated:pair.nominated,
      ice:pc.iceConnectionState,connected:pair.state==='succeeded'&&selected.dtlsState==='connected',
      state:pair.state,remoteLoop:remote.address==='127.0.0.1',local:local.candidateType,
      protocol:local.protocol,relay:local.relayProtocol||null};
    for(const kind of ['audio','video']){
      const matches=values.filter(s=>s.type==='inbound-rtp'&&s.kind===kind);
      if(matches.length!==1)return failure(kind+(matches.length?'_many':'_none'));
      const track=matches[0];
      result[kind]={codec:data.get(track.codecId)?.mimeType,received:track.packetsReceived,
        lost:track.packetsLost,bytes:track.bytesReceived,decoded:track.framesDecoded,
        frozen:track.freezeCount,dropped:track.framesDropped,width:track.frameWidth,height:track.frameHeight,
        concealed:track.concealedSamples};
    }
    return result;
  }
  if(!pc)throw Error('missing peer');
  if(m.action==='answer'){
    mark.start=performance.now();
    await pc.setRemoteDescription({type:'answer',sdp:m.sdp});
    return await new Promise(resolve=>{
      const poll=()=>{
        const state=pc.connectionState;
        const elapsed=Math.round(performance.now()-mark.start);
        if(mark.first||state==='failed'||elapsed>=5500){
          resolve({state,elapsed,first:mark.first===null?null:Math.round(mark.first-mark.start)});
        }else setTimeout(poll,25);
      };
      poll();
    });
  }
  if(m.action==='probe'){
    window.time+=m.advance;
    const config={iceServers:[m.udp]};
    if(m.stun!==null)config.iceServers.push({urls:'stun:127.0.0.1:'+m.stun});
    const trace={at:window.time,direct:null,udp:null,vote:null};
    const current={wakeState:m.busy?'checking':'waiting'};
    const eligible=()=>window.pc===pc&&pc.connectionState==='connected'&&
      !document.hidden&&api.idle(current);
    const direct=async()=>trace.direct=await api.probeUdp(config);
    const relay=async()=>{
      const pending=api.probeUdpRelay(config);
      if(m.interrupt)current.userSpeaking=true;
      return trace.udp=await pending;
    };
    await control.check(pc,window.time,eligible,direct,tier=>{trace.vote=window.promoted=tier;},relay);
    return trace;
  }
  if(m.action==='end'){
    const v=document.querySelector('video');
    v.cancelVideoFrameCallback(mark.callback);
    pc.ontrack=null;
    pc.close();window.pc=null;v.srcObject=null;
    return {closed:pc.signalingState==='closed'};
  }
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
    await page.route('**/*',r=>{external++;return r.abort();});
    await page.setContent('<!doctype html><style>body{margin:0}</style><video muted autoplay playsinline></video>');
    const client=path.join(__dirname,'rtc_transport.js');
    await page.addScriptTag({path:fs.existsSync(client)?client:
      path.join(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2/rtc_transport.js')});
    for await(const line of input){
      const m=JSON.parse(line);
      validate(m);
      if(m.action==='quit'){
        emit({scriptErrors,external,browser:browser.version(),released:await page.evaluate(()=>!window.pc)});
        return;
      }
      emit(await page.evaluate(drive,m));
    }
  }finally{lines.close();await browser.close();}
}
if(require.main===module)main().catch(()=>{emit({error:'route_lab'});process.exitCode=1;});
module.exports={validate,drive};
