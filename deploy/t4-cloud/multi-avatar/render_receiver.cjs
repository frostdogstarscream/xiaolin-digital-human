'use strict';
// Optional Playwright init script. Only numbers leave the trial page.
// Sample at native scale without resampling the video or persisting pixels.
function sampleRender() {
  const stats = window.renderSamples = {edges:[], avMs:[], fps:[], errors:0};
  const canvas = document.createElement('canvas');
  canvas.width = 384;
  canvas.height = 384;
  const ctx = canvas.getContext('2d',{willReadFrequently:true});
  let busy = false;
  window.renderTimer = setInterval(async () => {
    const pc = window.qwenDemo?.pc;
    const v = document.querySelector('#avatar');
    if (busy || pc?.connectionState!=='connected' || v?.readyState<2 || !v ||
        v.videoWidth!==1080 || v.videoHeight!==1920 || v.paused) return;
    busy=true;
    try {
      const streams=[...(await pc.getStats()).values()].filter(x=>x.type==='inbound-rtp');
      if (window.qwenDemo.pc!==pc) return;
      const audio=streams.find(x=>x.kind==='audio'), video=streams.find(x=>x.kind==='video');
      if (Number.isFinite(video?.framesPerSecond)) stats.fps.push(video.framesPerSecond);
      const offset=audio?.estimatedPlayoutTimestamp-video?.estimatedPlayoutTimestamp;
      if (Number.isFinite(offset) && audio.estimatedPlayoutTimestamp>0 && video.estimatedPlayoutTimestamp>0) {
        stats.avMs.push(Math.round(offset));
      }
      ctx.drawImage(v,348,300,384,384,0,0,384,384);
      const d=ctx.getImageData(0,0,384,384).data;
      let sum=0, count=0;
      for(let y=1;y<383;y+=2) for(let x=1;x<383;x+=2){
        const i=4*(384*y+x)+1;
        const lap=4*d[i]-d[i-4]-d[i+4]-d[i-1536]-d[i+1536];
        sum+=lap*lap;count++;
      }
      stats.edges.push(+(sum/count).toFixed(3));
      // The isolated standby trial spans two hours plus warm-up and follow-ups.
      if(stats.edges.length>=8200)clearInterval(window.renderTimer);
    }catch{stats.errors++;}
    finally{busy=false;}
  },1000);
}
module.exports={sampleRender};
