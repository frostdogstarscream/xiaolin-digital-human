'use strict';
// Receiver-only timing on the isolated validation tab, no audio PCM, pixels
// or network settings. The local loopback calibration passes its own getPeer.
function sampleClock(getPeer) {
  if (!getPeer) {
    if (location.origin !== 'https://127.0.0.1:6445' || window !== window.top) return;
    getPeer=()=>window.qwenDemo?.pc;
  }
  const raw=window.mediaClock={audio:[],video:[],errors:0,invalid:0,overflow:0,changed:0,missing:0};
  const mask=0xffffff;
  let owner,audio,video,last;
  const now=()=>Math.round(performance.now()*10)/10;
  const tick=t=>Number.isInteger(t)&&t>=0&&t<2**32;
  function sourceTime(s) {
    if (!s || !Number.isFinite(s.timestamp)) return null;
    const t=s.timestamp>1e12?s.timestamp-performance.timeOrigin:s.timestamp;
    return t>=0 && Math.abs(performance.now()-t)<1000?Math.round(t*10)/10:null;
  }
  function active() {
    const pc=getPeer();
    if (!pc || pc.connectionState!=='connected') return false;
    if (owner && owner!==pc) {raw.changed=1;return false;}
    if (!audio || !video) {
      const rx=pc.getReceivers();
      const a=rx.filter(r=>r.track?.kind==='audio'),v=rx.filter(r=>r.track?.kind==='video');
      if (a.length!==1 || v.length!==1) return false;
      owner=pc;audio=a[0];video=v[0];
    }
    return !raw.changed;
  }
  function add(list,item) {
    if (list.length>=6000) raw.overflow++;
    else list.push(item);
  }
  const timer=setInterval(()=>{
    try {
      if (!active()) return;
      const values=audio.getSynchronizationSources();
      if (!values.length) return;
      if (values.length!==1) {raw.invalid++;return;}
      const s=values[0];
      if (s.rtpTimestamp===last && last!==undefined) return;
      const time=sourceTime(s);
      if (!tick(s.rtpTimestamp)||time===null) {raw.invalid++;return;}
      last=s.rtpTimestamp;
      const audible=Number.isFinite(s.audioLevel)?Number(s.audioLevel>=.01):null;
      add(raw.audio,[last&mask,time,now(),audible]);
    } catch {raw.errors++;}
  },8);
  function attach() {
    const player=document.querySelector('#avatar');
    if (!player?.requestVideoFrameCallback) {raw.errors++;return;}
    const frame=(_,m)=>{
      try {
        if (active()) {
          if (!tick(m.rtpTimestamp)) {raw.invalid++;return;}
          const entries=video.getSynchronizationSources();
          const source=entries.length===1?entries[0]:null;
          const stamp=source?.rtpTimestamp===m.rtpTimestamp?sourceTime(source):null;
          if (stamp==null) raw.missing++;
          add(raw.video,[m.presentedFrames,Math.round(m.presentationTime),
              Math.round(m.expectedDisplayTime*10)/10,m.rtpTimestamp&mask,stamp]);
        }
      } catch {raw.errors++;}
      finally {player.requestVideoFrameCallback(frame);}
    };
    player.requestVideoFrameCallback(frame);
  }
  if (document.readyState==='loading') document.addEventListener('DOMContentLoaded',attach,{once:true});
  else attach();
  window.addEventListener('pagehide',()=>clearInterval(timer),{once:true});
}
module.exports={sampleClock};
