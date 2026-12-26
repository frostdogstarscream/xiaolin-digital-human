'use strict';
// An isolated shadow reader only. No active probe, additional connection,
// changed RTCStats objects, or new deadline. Do not store identifiers.
function checkingStamp(stats,video,at){
  const all=[...stats.values()];
  const one=test=>{
    const matches=all.filter(test);
    return matches.length===1?matches[0]:null;
  };
  const t=one(r=>r.type==='transport'),p=t&&stats.get(t.selectedCandidatePairId);
  const a=one(r=>r.type==='inbound-rtp'&&r.kind==='audio');
  const v=one(r=>r.type==='inbound-rtp'&&r.kind==='video');
  if(!p||!a||!v||t.dtlsState!=='connected'||p.type!=='candidate-pair'||!p.nominated||
     p.state!=='in-progress'||p.id!==t.selectedCandidatePairId||
     (p.transportId!==undefined&&p.transportId!==t.id)||
     a.transportId!==t.id||v.transportId!==t.id||!Number.isSafeInteger(t.selectedCandidatePairChanges)||
     t.selectedCandidatePairChanges<0||[...stats.entries()].some(([key,row])=>
        ['transport','inbound-rtp'].includes(row.type)&&row.id!==key))return null;
  const ids=[t.id,p.id,p.localCandidateId,p.remoteCandidateId,a.id,v.id];
  if(!ids.every(id=>typeof id==='string'&&id.length>0&&id.length<1024)||
     new Set(ids).size!==6||![a,v].every(r=>Number.isSafeInteger(r.ssrc)&&
       r.ssrc>=0&&r.ssrc<=4294967295&&Number.isFinite(r.timestamp)&&r.timestamp>0))return null;
  const q=video.getVideoPlaybackQuality();
  const counts=[a.bytesReceived,a.packetsReceived,v.bytesReceived,v.packetsReceived,
                v.framesDecoded,q.totalVideoFrames-q.droppedVideoFrames];
  if(!counts.concat(q.totalVideoFrames,q.droppedVideoFrames).every(x=>Number.isSafeInteger(x)&&x>=0)||
     !counts.every(x=>x>0))return null;
  return {at,path:ids.concat(t.selectedCandidatePairChanges,a.ssrc,v.ssrc),
          counts:counts.concat(a.timestamp,v.timestamp)};
}

function createReader({get,stamp,api,live,wait,now,readAt,video,report,result}){
  let used=false,last=null;
  return async function(){
    const start=now(),read={at:readAt()},index=result.reads.length;
    result.reads.push(read);
    const first=await get();
    let selected=first;
    const raw=report(first),at=now();
    let chosen=raw;
    if(!used&&live()&&at-start<=30&&raw.relay==='tcp'&&raw.issues.length===1&&
       raw.issues[0]==='pair'&&raw.detail.pair==='in-progress'){
      const pending=stamp(first,video,at);
      if(pending&&(!last||api.progress(last,pending))){
        used=true;
        const probe=result.probe={index,first:{...raw,end:readAt()},outcome:'cancel'};
        await wait(100);
        if(live()&&now()-at>=98&&now()-start<155){
          probe.again=readAt();
          const second=await get();
          const next=report(second),end=now();
          probe.second={...next,end:readAt()};
          const fresh=api.capture(second,video,end);
          if(!live()||end-start>=180)probe.outcome='cancel';
          else if(!fresh||next.issues.length||next.relay!=='tcp')probe.outcome='unconfirmed';
          else if(!pending.path.every((v,i)=>fresh.path[i]===v))probe.outcome='changed';
          else if(!pending.counts.every((v,i)=>fresh.counts[i]>v))probe.outcome='stalled';
          else{
            selected=second;chosen=next;
            probe.outcome='confirmed';
            probe.delta=fresh.counts.map((v,i)=>Math.round(v-pending.counts[i]));
          }
        }
      }
    }
    Object.assign(read,chosen,{end:readAt()});
    last=api.capture(selected,video,now());
    return selected;
  };
}

function code(){
  return '(()=>{'+checkingStamp.toString()+'\n'+createReader.toString()+
    '\nwindow.verifiedReader=options=>createReader({...options,stamp:checkingStamp});})();';
}
module.exports={checkingStamp,createReader,code};
