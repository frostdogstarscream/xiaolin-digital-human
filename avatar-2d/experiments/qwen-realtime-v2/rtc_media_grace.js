// Validation only. Keep the six-second deadline unless receive, decode
// and presentation are still progressing on this same idle conversation.
// The standalone B4.152 lab keeps its original version for reproduction.
(function(root){
'use strict';
const value = x => Number.isSafeInteger(x) && x >= 0;
const id = x => typeof x==='string' && x.length>0 && x.length<1024;
const active = pc => pc.iceConnectionState==='connected' || pc.iceConnectionState==='completed';
function only(rows, test){
  const list=rows.filter(test);
  return list.length===1?list[0]:null;
}
function capture(stats, video, at){
  const rows=[];
  for(const [key,row] of stats.entries()){
    if((row.type==='transport'||row.type==='inbound-rtp')&&key!==row.id)return null;
    rows.push(row);
  }
  const t=only(rows,x=>x.type==='transport');
  if(t?.dtlsState!=='connected' || !id(t.selectedCandidatePairId))return null;
  const pair=stats.get(t.selectedCandidatePairId);
  if(pair?.type!=='candidate-pair'||pair.id!==t.selectedCandidatePairId||
      pair.nominated!==true||pair.state!=='succeeded')return null;
  const inbound=kind=>only(rows,x=>x.type==='inbound-rtp'&&x.kind===kind);
  const a=inbound('audio'), v=inbound('video');
  if(!a||!v||a.transportId!==t.id||v.transportId!==t.id)return null;
  const path=[t.id,pair.id,pair.localCandidateId,pair.remoteCandidateId,a.id,v.id];
  // Re-selection of the same candidate pair still breaks continuity.
  // Keep compatibility with reports consistently omitting this counter.
  const changes=t.selectedCandidatePairChanges;
  if(!path.every(id)||new Set(path).size!==path.length||
     (pair.transportId!==undefined&&pair.transportId!==t.id)||
     (changes!==undefined&&!value(changes)))return null;
  const q=video.getVideoPlaybackQuality();
  if(!value(q.totalVideoFrames)||!value(q.droppedVideoFrames))return null;
  const counts=[a.bytesReceived,a.packetsReceived,v.bytesReceived,v.packetsReceived,v.framesDecoded,
                q.totalVideoFrames-q.droppedVideoFrames];
  if(!counts.every(value)||!Number.isFinite(at))return null;
  // A retained RTCStats ID alone does not prove that the same media
  // source is still live. Reject an SSRC change or cached report even
  // when the JS polling clock and byte counters keep advancing.
  const sources=[a,v];
  if(!sources.every(x=>value(x.ssrc)&&x.ssrc<=0xffffffff&&
      Number.isFinite(x.timestamp)&&x.timestamp>=0))return null;
  return {at,path:[...path,changes,...sources.map(x=>x.ssrc)],
          counts:[...counts,...sources.map(x=>x.timestamp)]};
}
function progress(a,b){
  return !!a&&!!b&&b.at-a.at>=180&&b.at-a.at<=620&&
    b.path.every((p,i)=>p===a.path[i])&&b.counts.every((v,i)=>v>a.counts[i]);
}

function watch(api,pc,current,timeout,stable,context,clock=globalThis){
  let ended=false, seen=false, trial=null, pending=null;
  const now=()=>clock.performance.now();
  const base=()=>api.peerDeadline(pc,current,decide,stable);
  let deadline=base();
  function cancel(){
    if(!trial)return;
    const old=trial;
    trial=null;
    for(const t of [old.sample,old.timer,old.limit,old.fresh])clock.clearTimeout(t);
    old.last=old.ctx=null;
  }
  function close(){
    if(ended)return;
    ended=true;cancel();deadline.close();
  }
  function expire(){
    if(ended)return;
    const valid=current();
    close();
    if(valid)timeout();
  }
  function usable(r){
    try{
      const ctx=context();
      if(!ctx||ctx.idle!==true||!ctx.stream||!ctx.session||!ctx.owner||ctx.owner.readyState!==1||
          !active(pc)||!['connecting','disconnected'].includes(pc.connectionState)||
          ctx.video.srcObject!==ctx.stream||ctx.video.ownerDocument.hidden!==false||
          ctx.video.paused!==false||ctx.video.ended!==false||!value(ctx.video.readyState)||ctx.video.readyState<2)return false;
      const tracks=ctx.stream.getTracks();
      const receivers=pc.getReceivers();
      if(tracks.length!==2||receivers.length!==2||!tracks.every(t=>receivers.some(r=>r.track===t))||!['audio','video'].every(k=>tracks.some(t=>
        t.kind===k && t.readyState==='live'&&t.enabled===true&&t.muted===false)))return false;
      const refs=[ctx.video,ctx.stream,ctx.owner,ctx.session,
                  ...['audio','video'].map(k=>tracks.find(t=>t.kind===k))];
      if(!r.ctx)r.ctx=refs;
      return r.ctx.every((v,i)=>refs[i]===v);
    }catch{return false;}
  }
  function decline(r){
    if(trial!==r)return;
    if(r.extended)expire();
    else{
      r.rejected=true;
      for(const t of [r.sample,r.timer,r.fresh])clock.clearTimeout(t);
      r.last=r.ctx=null;
    }
  }
  function observe(){
    if(ended)return;
    if(!current()){close();return;}
    if(pc.connectionState==='connected'){
      if(trial?.extended)deadline=base();
      cancel();seen=true;
    }else if(seen&&!trial){
      const r=trial={start:now(),last:null,samples:0,extended:false,rejected:false};
      if(!usable(r))decline(r);
      else r.sample=clock.setTimeout(()=>poll(r),4950);
    }else if(trial&&!trial.rejected&&!usable(trial)){
      decline(trial);
    }
    if(!ended)deadline.observe();
  }
  function update(r){
    if(ended||r!==trial||r.rejected)return false;
    if(!current()){close();return false;}
    if(pc.connectionState==='connected'){observe();return false;}
    if(!usable(r)||now()-r.start>=11500){decline(r);return false;}
    return true;
  }
  function decide(){
    const r=trial;
    if(!r){expire();return;}
    if(!update(r)||r.samples<3||now()-r.last.at>620){
      if(r===trial)expire();
      return;
    }
    r.extended=true;
    r.limit=clock.setTimeout(()=>{if(trial===r&&update(r))expire();},
                             Math.max(0,11500-(now()-r.start)));
  }
  async function poll(r){
    if(!update(r))return;
    // At most one pending read across failures, reversals and repeated masks.
    if(pending){decline(r);return;}
    const start=now(), token=pending={};
    r.timer=clock.setTimeout(()=>decline(r),180);
    try{
      const stats=await pc.getStats();
      if(!update(r))return;
      const sample=capture(stats,r.ctx[0],now());
      if(!sample||now()-start>180||(r.last&&!progress(r.last,sample))){decline(r);return;}
      r.last=sample;r.samples++;
      clock.clearTimeout(r.fresh);
      r.fresh=clock.setTimeout(()=>{if(trial===r&&update(r))decline(r);},620);
      r.sample=clock.setTimeout(()=>poll(r),Math.max(0,400-(now()-start)));
    }catch{decline(r);}
    finally{
      if(pending===token)pending=null;
      clock.clearTimeout(r.timer);
    }
  }
  function input(){
    if(!trial||ended)return;
    // If the peer already recovered, resolve the race with its queued event.
    if(pc.connectionState==='connected'){observe();return;}
    decline(trial);
  }
  function changeOwner(){
    if(ended)return;
    if(!current()){close();return;}
    // A new role cannot extend the old six-second timer by switching roles
    // repeatedly, inherit a late probe, or spend the old role's grace.
    seen=false;
    if(pc.connectionState==='connected'){
      cancel();deadline.close();deadline=base();observe();
    }else if(trial)decline(trial);
  }
  return {observe,close,input,changeOwner};
}

function bind(api,pc,current,timeout,stable,conversationOwner,demo,video,stream,clock=globalThis){
  let same=conversationOwner();
  const guard=watch(api,pc,current,timeout,stable,()=>({
    owner:demo.ws,session:demo.session,stream,video,
    idle:same()&&demo.listening===true&&demo.wakeState==='waiting'&&demo.provider===false&&
      demo.ws?.bufferedAmount===0&&api.idle(demo)
  }),clock);
  return {
    observe:guard.observe,close:guard.close,input:guard.input,
    changeOwner(){same=conversationOwner();guard.changeOwner();}
  };
}
const api={watch,capture,progress,bind};
if(typeof module==='object'&&module.exports)module.exports=api;
else root.AvatarMediaGrace=api;
})(globalThis);
