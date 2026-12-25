'use strict';

// Opt-in Playwright trial only. No packet payloads, addresses, absolute
// times, RTC identifiers, video pixels or audio samples leave this closure.
function installIngressTimeline(){
  if(window!==window.top || window.finishIngress)return;
  const out={version:1,period:60,rows:[],busy:0,errors:0,hidden:0,missing:0,
    changed:0,overflow:0,pending:0};
  let active=false,closed=false,prev=null,epoch=0,sequence=0;
  const now=()=>Math.round(performance.now());
  const number=(x,min=0)=>Number.isSafeInteger(x)&&x>=min?x:null;
  function stamp(value,finished){
    if(!Number.isFinite(value))return null;
    // Some runtimes return a cached report. Only accept page-relative
    // clocks, or timestamps whose origin can be mapped to this document.
    for(const ms of [value-performance.timeOrigin,value]){
      const t=Math.round(ms);
      if(t>=0 && t<=finished+2 && finished-t<=1000)return t;
    }
    return null;
  }
  function age(report){
    if(!Number.isFinite(report.lastPacketReceivedTimestamp))return null;
    const ms=Math.round(report.timestamp-report.lastPacketReceivedTimestamp);
    return ms>=0&&ms<=60000?ms:null;
  }
  function hidden(){
    if(!closed&&document.hidden){out.hidden++;prev=null;}
  }
  document.addEventListener('visibilitychange',hidden);
  const tick=async()=>{
    if(closed||out.overflow)return;
    const pc=window.qwenDemo?.pc;
    if(document.hidden||pc?.connectionState!=='connected'){prev=null;return;}
    if(active){out.busy++;return;}
    const i=++sequence;
    const start=now();
    active=true;
    try{
      const report=await pc.getStats();
      if(closed)return;
      const end=now();
      if(document.hidden||pc!==window.qwenDemo?.pc||pc.connectionState!=='connected'){
        out.changed++;prev=null;return;
      }
      let v=null,a=null;
      for(const r of report.values()){
        if(r.type!=='inbound-rtp')continue;
        if(r.kind==='video'){
          if(v){out.missing++;prev=null;return;}
          v=r;
        }else if(r.kind==='audio'){
          if(a){out.missing++;prev=null;return;}
          a=r;
        }
      }
      if(!v?.id||!a?.id){out.missing++;prev=null;return;}
      if(prev?.pc!==pc||prev?.v!==v.id||prev?.a!==a.id){
        prev={pc,v:v.id,a:a.id};epoch++;
      }
      const freeze=Number.isFinite(v.totalFreezesDuration)&&v.totalFreezesDuration>=0?
        number(Math.round(v.totalFreezesDuration*1000)):null;
      const video=document.querySelector('#avatar');
      let quality;
      try{quality=video?.getVideoPlaybackQuality?.();}catch{}
      out.rows.push([i,epoch,start,end,stamp(v.timestamp,end),stamp(a.timestamp,end),
        age(v),age(a),number(v.packetsReceived),number(a.packetsReceived),
        number(v.framesReceived),number(v.framesDecoded),number(v.framesDropped),
        number(v.keyFramesDecoded),number(v.packetsLost,-2147483648),
        number(a.packetsLost,-2147483648),number(v.freezeCount),freeze,
        number(quality?.totalVideoFrames),number(quality?.droppedVideoFrames),
        +(!!video&&!video.paused&&!video.ended&&video.readyState>=2)]);
      if(out.rows.length>=3072){out.overflow=1;clearInterval(timer);}
    }catch{
      if(!closed){out.errors++;prev=null;}
    }finally{active=false;}
  };
  const timer=setInterval(tick,out.period);
  window.finishIngress=()=>{
    if(!closed){
      out.pending=+active;
      clearInterval(timer);
      document.removeEventListener('visibilitychange',hidden);
      closed=true;prev=null;
    }
    return out;
  };
}
module.exports={installIngressTimeline};
