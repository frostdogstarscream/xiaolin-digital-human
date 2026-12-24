'use strict';
// Observed samples are held fixed. This replay cannot predict changed delays or speech latency.
const {readFileSync} = require('node:fs');
const {gunzipSync} = require('node:zlib');
const {join} = require('node:path');
const {bindReceiver,observeBuffer}=require('../../../avatar-2d/experiments/qwen-realtime-v2/rtc_transport.js');

function replay(rows){
  const pc={};
  for(const kind of ['audio','video'])bindReceiver(pc,{track:{kind},jitterBufferTarget:null},60,true,'align');
  const result={windows:rows.length,paired:0,tcp:0,eligible:0,with_loss:0,first:null,
    at_observed_switch:0,target_if_idle:0,first_freeze:null,freezes:0};
  let last;
  for(const row of rows){
    if(row.freezeCount>0){
      result.freezes+=row.freezeCount;
      result.first_freeze??=row.window;
    }
    if(row.route_id===3)result.tcp++;
    if(Number.isFinite(row.audio_buffer_ms)&&Number.isFinite(row.video_buffer_ms))result.paired++;
    const next={...row};
    delete next.playout_target_ms;
    delete next.playout_eligible;
    observeBuffer(pc,next,true,true);
    if(next.playout_eligible===1){
      if(next.route_id!==3)throw Error('Unexpected activation on a different path');
      result.first??=next.window;
      result.eligible++;
      if(next.audio_lost>0||next.video_lost>0)result.with_loss++;
      if(last!=null&&row.playout_target_ms!=null&&last!==row.playout_target_ms)result.at_observed_switch++;
    }
    if(next.playout_target_ms===240)result.target_if_idle++;
    last=row.playout_target_ms;
  }
  return result;
}

function analyze(dir){
  const groups=new Map();
  const text=gunzipSync(readFileSync(join(dir,'media.jsonl.gz'))).toString();
  for(const line of text.split('\n')){
    if(!line)continue;
    const row=JSON.parse(line);
    if(!/^[a-f\d]{12}-[a-z0-9_]+$/.test(row.run))throw Error('Unexpected trial identity');
    if(!groups.has(row.run))groups.set(row.run,[]);
    const windows=groups.get(row.run);
    if(row.window!==windows.length+1)throw Error('Missing or reordered window');
    windows.push(row);
  }
  return Array.from(groups,([run,rows])=>({run,...replay(rows)}));
}

if(require.main===module)console.log(JSON.stringify(analyze(process.argv[2])));
module.exports={analyze,replay};
