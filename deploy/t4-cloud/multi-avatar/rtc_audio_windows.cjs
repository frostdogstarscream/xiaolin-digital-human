'use strict';

// Playwright init script for isolated calls. Observe completed, unfiltered
// getStats() reads from the page. No extra polling, PCM, addresses or text.
function installAudioWindows(){
  if(window.audioWindows)throw Error('Duplicate audio observer');
  const Peer=window.RTCPeerConnection;
  const log={version:1,rows:[],reads:0,errors:0,resets:0,stale:0,drops:0,
    starts:0,ends:0,interrupts:0,truncated:0};
  let prev=null,port=null,peer=null,owner=null,open=false,boundary=0,pulses=0,stopped=false;
  function pulse({data}){
    const video=document.querySelector('#avatar'),mic=window.qwenDemo?.mic;
    if(!stopped && Number.isFinite(data) && data>=0 && mic?.meter?.port===port &&
       mic.context?.state==='running' && video && !video.muted && !video.paused &&
       video.volume>0 && !video.ended)pulses++;
  }
  function clear(){
    port?.removeEventListener('message',pulse);
    port=null;prev=null;peer=null;pulses=0;
  }
  function signal(type,socket){
    const demo=window.qwenDemo;
    if(stopped || !demo?.pc || !socket || demo.ws!==socket)return;
    if(type==='playing'){open=true;log.starts++;}
    else if(type==='playback_done'){open=false;log.ends++;}
    else if(type==='interrupted'){open=false;log.interrupts++;}
    else return;
    owner=demo.pc;
    boundary++;
  }
  function stop(){
    stopped=true;
    clear();
    return log;
  }
  function invalid(){
    if(prev)log.resets++;
    clear();
  }
  const delta=(x,y)=>Number.isSafeInteger(x)&&Number.isSafeInteger(y)&&x>=y&&y>=0?x-y:null;
  function observe(pc,report){
    if(stopped || pc!==window.qwenDemo?.pc)return;
    log.reads++;
    if(owner && owner!==pc){owner=null;open=false;invalid();}
    const mic=window.qwenDemo.mic, next=mic?.meter?.port;
    const video=document.querySelector('#avatar');
    if(pc.connectionState!=='connected'||!next||!video)return invalid();
    const audios=[];
    for(const s of report.values())if(s.type==='inbound-rtp'&&s.kind==='audio')audios.push(s);
    const a=audios[0];
    if(audios.length!==1||!a.id||!Number.isFinite(a.timestamp))return invalid();
    if(port!==next||peer!==pc||prev&&prev.id!==a.id){
      invalid();
      peer=pc;port=next;
      port.addEventListener('message',pulse);
    }
    const dt=prev?a.timestamp-prev.t:0;
    if(prev && dt<0){log.stale++;return;}
    if(prev && dt<350)return;
    // Copy only cumulative numbers. The identifier is checked locally.
    const t=performance.now();
    const cur={id:a.id,t:a.timestamp,local:t,open,boundary,pulses,
      live:!document.hidden&&!video.paused&&!video.muted&&!video.ended&&video.volume>0&&
           mic.context?.state==='running'&&!!mic.remote,
      duration:a.totalSamplesDuration,energy:a.totalAudioEnergy,lost:a.packetsLost,
      total:a.totalSamplesReceived,concealed:a.concealedSamples,
      silent:a.silentConcealedSamples,removed:a.removedSamplesForAcceleration,
      inserted:a.insertedSamplesForDeceleration};
    if(prev){
      const movement=cur.duration-prev.duration,energy=cur.energy-prev.energy;
      const received=delta(cur.total,prev.total);
      const concealed=delta(cur.concealed,prev.concealed);
      const silent=delta(cur.silent,prev.silent);
      const acc=delta(cur.removed,prev.removed),dec=delta(cur.inserted,prev.inserted);
      // A negative packet change can reflect late arrivals, never clamp to zero.
      const lost=Number.isSafeInteger(cur.lost)&&Number.isSafeInteger(prev.lost)?
        cur.lost-prev.lost:null;
      const rms=[cur.energy,prev.energy,cur.duration,prev.duration].every(n=>Number.isFinite(n)&&n>=0)&&
        energy>=0&&movement>0&&energy<=movement?Math.sqrt(energy/movement):null;
      const count=pulses-prev.pulses;
      const wall=Math.max(0,t-prev.local);
      const usable=cur.live&&prev.live&&wall>0&&dt<=2600&&Math.abs(dt-wall)<=150&&
        rms!==null&&received>0&&concealed!==null&&silent!==null&&silent<=concealed&&
        acc!==null&&dec!==null&&lost!==null;
      // 0 unavailable, 1 quiet, 2 sustained reply, 3 boundary, 4 other.
      // Meter pulses use the same 20 ms energy floor as the reply worklet.
      let state=0;
      if(usable){
        if(boundary!==prev.boundary)state=3;
        else if(open && count>=2 && rms*rms>=1e-5)state=2;
        else if(!open && count===0 && rms*rms<1e-5)state=1;
        else state=4;
      }
      log.rows.push([Math.round(dt),Math.round(wall),state,+open,boundary-prev.boundary,
        count,rms===null?null:Math.round(rms*1e6),received,lost,concealed,silent,acc,dec,
        rms===null?null:Math.round(movement*1000)]);
      if(log.rows.length>=4096){log.truncated=1;stop();return;}
    }
    prev=cur;
  }
  window.audioWindows={signal,stop};
  window.RTCPeerConnection=class extends Peer{
    getStats(...args){
      const report=super.getStats(...args);
      if(!stopped && !args.length && this===window.qwenDemo?.pc){
        report.then(rows=>{
          try{observe(this,rows);}catch{log.errors++;invalid();}
        },()=>{if(!stopped && this===window.qwenDemo?.pc){log.drops++;invalid();}});
      }
      return report;
    }
  };
}
module.exports={installAudioWindows};
