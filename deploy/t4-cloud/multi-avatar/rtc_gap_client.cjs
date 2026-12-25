'use strict';
// Imported only by the private, muted test page. No model or role script.
const path=require('node:path');
const fs=require('node:fs');

function validate(options){
  if(!options || !['A','B'].includes(options.arm) ||
     !['clean','once','cluster','spaced'].includes(options.schedule) ||
     Object.keys(options).length!==2)throw Error('Invalid gap test');
}

async function install(page,options){
  validate(options);
  for(const name of ['rtc_transport.js','performance_monitor.js']){
    const local=path.join(__dirname,name);
    await page.addScriptTag({path:fs.existsSync(local)?local:
      path.join(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2',name)});
  }
  await page.evaluate(({arm,schedule})=>{
    const transport=window.AvatarTransport,health=window.AvatarPerformance;
    const gaps=transport.frameStats();
    let last,shown;
    const tracks={};
    function attach(pc,receiver){
      if(tracks[receiver.track.kind])throw Error('Duplicate track');
      tracks[receiver.track.kind]=receiver;
      transport.bindReceiver(pc,receiver,60,true);
    }
    function frame(meta){
      gaps.observe(meta);
      shown=meta.presentedFrames;
    }
    function read(stats){
      const data=health.snapshot(stats,shown);
      const row=health.measure(last,data);
      const timing=gaps.read();
      if(last&&(!row||data.audio?.id!==last.audio?.id||data.video?.id!==last.video?.id||
        data.audio?.ssrc!==last.audio?.ssrc||data.video?.ssrc!==last.video?.ssrc))
        throw Error('Inconsistent measurement');
      last=data;
      const target=()=>{
        const a=tracks.audio.jitterBufferTarget,v=tracks.video.jitterBufferTarget;
        if(a!==v||![60,90,120].includes(a))throw Error('Unverified jitter hints');
        return a;
      };
      const before=target();
      if(row){
        Object.assign(row,timing,{route_id:data.route_id});
        // This represents idle playback throughout. Only B enables the single
        // loss-free gap experiment. The ordinary controller remains unchanged.
        transport.observeBuffer(window.pc,row,true,true,arm==='B');
      }
      return {arm,schedule,before,after:target(),row};
    }
    window.gapLab={attach,frame,read};
  },options);
}

module.exports={validate,install};
