// Optional Playwright init script for comparing WebRTC playout delay.
// Collect interval deltas only. Do not retain network addresses, media or text.
'use strict';
function sampleReceiver() {
  window.trialJitter=[];
  window.trialStatsErrors=0;
  let last=null,reading=false;
  window.trialTimer=setInterval(async()=>{
    const pc=window.qwenDemo?.pc;
    if(reading)return;
    if(!pc||pc.connectionState!=='connected'){last=null;return;}
    reading=true;
    try{
      const stats=[...(await pc.getStats()).values()];
      const a=stats.find(x=>x.type==='inbound-rtp'&&x.kind==='audio');
      const v=stats.find(x=>x.type==='inbound-rtp'&&x.kind==='video');
      if(!a||!v||pc!==window.qwenDemo?.pc){last=null;return;}
      const delay=(x,y)=>{
        const count=x.jitterBufferEmittedCount-y.jitterBufferEmittedCount;
        const seconds=x.jitterBufferDelay-y.jitterBufferDelay;
        return count>0 && seconds>=0 ? Math.round(1000*seconds/count) : null;
      };
      const delta=(x,y)=>Number.isFinite(x)&&Number.isFinite(y)&&x>=y?x-y:null;
      const ms=x=>Number.isFinite(x)?Math.round(x*1000):null;
      if(last&&last.pc===pc&&last.a.id===a.id&&last.v.id===v.id){
        // Audio/video residence times, audio/video jitter (ms), then audio samples.
        window.trialJitter.push([
          delay(a,last.a),delay(v,last.v),ms(a.jitter),ms(v.jitter),
          delta(a.concealedSamples,last.a.concealedSamples),
          delta(a.removedSamplesForAcceleration,last.a.removedSamplesForAcceleration)
        ]);
        if(window.trialJitter.length>=4100)clearInterval(window.trialTimer);
      }
      last={pc,a,v};
    }catch{last=null;window.trialStatsErrors++;}
    finally{reading=false;}
  },2000);
}

module.exports = {sampleReceiver};
