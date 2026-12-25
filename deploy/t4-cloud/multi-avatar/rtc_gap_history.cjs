'use strict';
// Fixed historical counters only. No WebRTC object, signaling or media here.
const {bindReceiver,observeBuffer}=require('../../../avatar-2d/experiments/qwen-realtime-v2/rtc_transport.js');
const fields=['route_id','window_ms','framesDecoded','freezeCount','audio_lost','video_lost',
  'rtt_ms','receive_gap_ms','present_gap_ms','audio_buffer_ms','video_buffer_ms'];

function shadow(extra,quiet){
  const pc={};
  const tracks=['audio','video'].map(kind=>({track:{kind},jitterBufferTarget:null}));
  tracks.forEach(t=>bindReceiver(pc,t,60,true));
  return values=>{
    const row=Object.fromEntries(fields.map((name,i)=>[name,values[i]]));
    observeBuffer(pc,row,quiet,true,extra);
    const actual=tracks[0].jitterBufferTarget;
    if(![60,90,120].includes(actual)||tracks[1].jitterBufferTarget!==actual||
        row.playout_target_ms!==actual||(!quiet&&actual!==60))throw Error('paired hints');
    return actual
  }
}

function replay(segments){
  if(!Array.isArray(segments))throw Error('expected consecutive segments');
  return segments.map(rows=>{
    const controls=[shadow(false,true),shadow(true,true),shadow(false,false),shadow(true,false)];
    if(!Array.isArray(rows)||!rows.length)throw Error('missing segment');
    return rows.map(values=>{
      if(!Array.isArray(values)||values.length!==fields.length||
          !values.every(x=>Number.isSafeInteger(x)&&x>=0)||![1,2].includes(values[0])||
          values[1]<500||values[1]>1800)throw Error('invalid observation');
      return controls.map(control=>control(values))
    })
  })
}

if(require.main===module){
  const fs=require('node:fs');
  const input=JSON.parse(fs.readFileSync(0,'utf8'));
  if(JSON.stringify(input.fields)!==JSON.stringify(fields))throw Error('wrong fields');
  process.stdout.write(JSON.stringify(replay(input.segments)))
}
module.exports={replay};
