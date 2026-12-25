'use strict';
// Run the actual monitor in the private receiver page. The harness schedules
// its normal one-second tick and shares that report with the raw counter log.
const path=require('node:path');
const fs=require('node:fs');

function validate(o){
  if(o?.meter!==true||!['A','B'].includes(o.arm)||!['clean','cluster'].includes(o.schedule)||
      Object.keys(o).length!==3)throw Error('Invalid meter test');
}

async function install(page,options){
  validate(options);
  for(const name of ['rtc_transport.js','performance_monitor.js']){
    const local=path.join(__dirname,name);
    await page.addScriptTag({path:fs.existsSync(local)?local:
      path.join(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2',name)});
  }
  await page.evaluate(({arm,schedule})=>{
    const media=window.AvatarTransport,monitor=window.AvatarPerformance;
    const tracks={},enabled=arm==='B';
    let tick,stop,report,row,bytes=0,calls=0,windows=0,before;
    const demo={checkRoute:()=>{},wakeState:'waiting',ws:{
      readyState:1,bufferedAmount:0,send(value){
        const envelope=JSON.parse(value);
        if(envelope.type!=='media_metrics'||row)throw Error('Unexpected feedback');
        row=envelope.metrics;
        bytes=new TextEncoder().encode(value).length;
      }}};
    function attach(pc,receiver){
      const key=receiver.track.kind;
      if(tracks[key])throw Error('Duplicate receiver');
      tracks[key]=receiver;
      media.bindReceiver(pc,receiver,60,true);
    }
    function connect(pc){
      demo.pc=pc;
      if(enabled)monitor.tracePlayout(pc);
      const get=pc.getStats.bind(pc);
      pc.getStats=async()=>{
        calls++;
        report=await get();
        return report;
      };
      const real=window.setInterval;
      try{
        window.setInterval=(fn,ms)=>{
          if(ms!==1000||tick)throw Error('Unexpected cadence');
          tick=fn;
          return 0;
        };
        stop=monitor.watch(demo,document.querySelector('video'),document.createElement('span'),
          ()=>{throw Error('Unexpected reconnect');});
      }finally{window.setInterval=real;}
    }
    async function capture(){
      if(!tick)connect(window.pc);
      report=row=null;
      bytes=0;
      before=media.receiverHint(demo.pc);
      await tick();
      if(!report||calls!==++windows||!!row!==(windows>1))throw Error('Missing or duplicate sample');
      return report;
    }
    function read(stats){
      if(report!==stats)throw Error('Expected the same RTCStatsReport');
      return {arm:'A',schedule,before,after:media.receiverHint(demo.pc),row,enabled,calls,bytes};
    }
    window.gapLab={attach,frame:()=>{},capture,read,close:()=>stop?.()};
  },options);
}

module.exports={validate,install};
