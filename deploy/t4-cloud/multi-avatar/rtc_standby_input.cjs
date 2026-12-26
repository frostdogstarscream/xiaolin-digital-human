// Standby lab only. A boolean for the current synthetic packet. No queue,
// microphone acquisition, replay, network write or reconnection policy here.
(function(root){
'use strict';
function guard(progress,pc,q,video,owns,now=()=>performance.now()){
  const {ws,session,avatarId,mic}=q, stream=video.srcObject;
  let ended=false, baseline=null, qualified=false, pending=null, start=null, until=-Infinity;
  const inputs=mic?.stream?.getAudioTracks()||[], tracks=stream?.getTracks()||[];
  const live=t=>t.readyState==='live'&&t.enabled===true&&t.muted===false;
  const abnormal=()=>['disconnected','connecting'].includes(pc.connectionState);
  function stop(){
    ended=true;baseline=null;qualified=false;pending=null;
    return false;
  }
  function valid(){
    if(ended)return false;
    try{
      if(!owns()||q.pc!==pc||!session||q.session!==session||!avatarId||q.avatarId!==avatarId||
         !ws||q.ws!==ws||ws.readyState!==1||!(ws.bufferedAmount>=0&&ws.bufferedAmount<16384)||
         q.wantMic!==true||!mic||q.mic!==mic||mic.owner!==ws||!mic.active()||
         q.listening!==true||q.wakeState!=='waiting'||q.provider||q.coordinating||q.thinking||
         q.userSpeaking||q.speaking||!['connected','completed'].includes(pc.iceConnectionState)||
         !stream||video.srcObject!==stream||video.ownerDocument.hidden!==false||video.paused!==false||
         video.ended!==false||!(video.readyState>=2))return stop();
      const current=mic.stream.getAudioTracks(), remote=stream.getTracks(), receivers=pc.getReceivers();
      if(inputs.length!==1||current.length!==1||current[0]!==inputs[0]||!live(inputs[0])||
         tracks.length!==2||remote.length!==2||receivers.length!==2||
         !['audio','video'].every(k=>tracks.some(t=>t.kind===k&&live(t)&&
          remote.includes(t)&&receivers.some(r=>r.track===t))))return stop();
      return true;
    }catch{return stop();}
  }
  function fresh(t){
    return qualified&&Number.isFinite(t)&&t>=baseline.at&&t-baseline.at<=620&&
      (!pending||t-pending.at<=180);
  }
  function change(){
    if(!valid())return false;
    const t=now();
    if(!abnormal())return stop();
    if(start===null){
      if(!fresh(t)||baseline.state!=='connected')return stop();
      start=t;until=t+6000;
    }
    return allowed();
  }
  function allowed(){
    if(!valid()||start===null)return false;
    const t=now();
    return (abnormal()&&t>=start&&t<until&&fresh(t))||stop();
  }
  // Consume the exact same report as the lab observer. Reject stale,
  // asynchronous completions and never carry a grant over a new outage.
  function begin(){
    if(!valid())return null;
    const at=now(), state=pc.connectionState;
    if(!Number.isFinite(at)||pending||(start===null?state!=='connected':!allowed())){
      stop();return null;
    }
    const read=pending={at};
    return stats=>{
      if(!valid()||pending!==read)return stop();
      const t=now();
      if(!Number.isFinite(t)||t<at||t-at>180||(start===null?pc.connectionState!=='connected':!allowed()))
        return stop();
      pending=null;
      try{
        const snapshot=progress.capture(stats,video,t);
        if(!snapshot||state!==pc.connectionState)return stop();
        // The calibration helper binds a single audio/video pair by stats
        // IDs. Also reject a new SSRC or cached report under an unchanged ID.
        const inbound=snapshot.path.slice(-2).map(k=>stats.get(k));
        if(!inbound.every(x=>Number.isSafeInteger(x.ssrc)&&x.ssrc>=0&&
          Number.isFinite(x.timestamp)&&x.timestamp>=0))return stop();
        snapshot.path.push(...inbound.map(x=>x.ssrc));
        snapshot.counts.push(...inbound.map(x=>x.timestamp));
        if(baseline&&!progress.progress(baseline,snapshot))return stop();
        qualified=!!baseline;
        baseline={...snapshot,state};
        return true;
      }catch{return stop();}
    };
  }
  return {begin,change,allowed,stop};
}
if(typeof module==='object'&&module.exports)module.exports={guard};
else root.AvatarStandbyInput={guard};
})(globalThis);
