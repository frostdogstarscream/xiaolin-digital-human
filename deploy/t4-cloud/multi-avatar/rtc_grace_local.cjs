// Loopback receiver only. No real camera, microphone or speaker output.
'use strict';
async function offer(){
  const video=document.querySelector('video');
  const pc=window.receiver=new RTCPeerConnection({iceServers:[],bundlePolicy:'max-bundle'});
  video.srcObject=new MediaStream();
  pc.ontrack=({track})=>video.srcObject.addTrack(track);
  for(const kind of ['audio','video'])pc.addTransceiver(kind,{direction:'recvonly'});
  const desc=await pc.createOffer();
  await pc.setLocalDescription(desc);
  if(desc.sdp.includes('a=candidate:'))throw Error('offer');
  return desc.sdp;
}
async function measure({arm,scenario,sdp}){
  const pc=window.receiver, video=document.querySelector('video');
  const pause=t=>new Promise(r=>setTimeout(r,t));
  const get=pc.getStats.bind(pc);
  const stream=video.srcObject;
  await pc.setRemoteDescription({type:'answer',sdp});
  const until=performance.now()+6000;
  let baseline;
  async function read(){
    const stats=await get(), rows=Array.from(stats.values());
    const t=rows.find(r=>r.type==='transport');
    const pair=stats.get(t?.selectedCandidatePairId);
    const remote=stats.get(pair?.remoteCandidateId);
    const inbound=kind=>rows.find(r=>r.type==='inbound-rtp'&&r.kind===kind);
    const v=inbound('video'),a=inbound('audio');
    if(!v||!a||!pair||!remote||remote.address!=='127.0.0.1'||remote.protocol!=='udp'||
       pair.state!=='succeeded'||!pair.nominated||t.dtlsState!=='connected')return null;
    const mime=x=>stats.get(x.codecId)?.mimeType?.toLowerCase();
    if(mime(a)!=='audio/opus'||mime(v)!=='video/h264')return null;
    const q=video.getVideoPlaybackQuality();
    return {a:a.packetsReceived,v:v.packetsReceived,frames:q.totalVideoFrames-q.droppedVideoFrames};
  }
  do{
    await pause(60);
    baseline=await read();
    if(baseline?.frames>15&&baseline.a>15&&baseline.v>15&&!video.paused&&
       pc.connectionState==='connected'&&stream.getTracks().every(t=>!t.muted))break;
    baseline=null;
  }while(performance.now()<until);
  if(!baseline){
    const stats=await get(), rows=Array.from(stats.values());
    const t=rows.find(r=>r.type==='transport');
    const pair=stats.get(t?.selectedCandidatePairId);
    const remote=stats.get(pair?.remoteCandidateId);
    throw Error('ready '+JSON.stringify([pc.connectionState,video.paused,video.readyState,
      video.getVideoPlaybackQuality()?.totalVideoFrames,stream.getTracks().map(t=>t.muted),t?.dtlsState,
      pair?.state,pair?.nominated,remote?.address==='127.0.0.1',remote?.protocol,
      rows.filter(r=>r.type==='inbound-rtp').map(r=>[r.kind,r.packetsReceived,stats.get(r.codecId)?.mimeType])]));
  }
  let expired=null, reads=0, strikes=0, stable=0;
  const ctx={stream,video,session:'loop',owner:{readyState:1},idle:true};
  pc.getStats=(...args)=>{reads++;return get(...args);};
  const current=()=>window.receiver===pc;
  const expire=()=>{strikes++;expired=Math.round(performance.now()-start);};
  const healthy=()=>{stable++;};
  const api=window.AvatarTransport;
  const monitor=arm==='B'?window.AvatarMediaGrace.watch(api,pc,current,expire,healthy,()=>ctx):
    api.peerDeadline(pc,current,expire,healthy);
  const mask=value=>{
    Object.defineProperty(pc,'connectionState',{configurable:true,value});
    monitor.observe();
  };
  monitor.observe();
  const start=performance.now();
  const elapsed=()=>performance.now()-start;
  const waitTo=async t=>{while(elapsed()<t)await pause(Math.max(1,t-elapsed()));};
  let cut=null, before=null;
  async function suspend(){
    await window.cutMedia();
    cut=Math.round(elapsed());
    await pause(320);
    before=await read();
  }
  try{
    mask('disconnected');
    if(['audio','video','both'].includes(scenario)){await waitTo(800);await suspend();}
    await waitTo(1800);mask('connecting');
    if(scenario==='late'){await waitTo(6400);await suspend();}
    const length=scenario==='blink'?4000:scenario==='held'?12100:scenario==='flow'?10000:8000;
    await waitTo(length);
    delete pc.connectionState;
    if(pc.connectionState!=='connected')throw Error('physical state');
    monitor.observe();
    await pause(scenario==='blink'?2200:130);
    const after=await read();
    if(!after||stable!==0||!current())throw Error('end');
    const origin=before||baseline;
    return {scenario,arm,expired,reads,strikes,cut,length,physical:true,
      audio:after.a-origin.a,video:after.v-origin.v,frames:after.frames-origin.frames};
  }finally{
    monitor.close();delete pc.connectionState;pc.close();video.srcObject=null;
  }
}
window.graceLab={offer,measure};
