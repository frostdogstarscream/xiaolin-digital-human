'use strict';
// Consume only B4.31's anonymised submission number and local callback timestamp.
// Cut fixed one-second intervals. Never invent an observation after the last frame.
const {readFileSync}=require('node:fs');
const {gunzipSync}=require('node:zlib');
const {displayWindow}=require('./performance_monitor.js');

function replay(rows){
  if(!Array.isArray(rows)||!rows.length||rows.length>30000)
    throw new Error('empty or oversized input');
  let last=0,at=-1;
  for(const row of rows){
    if(!Array.isArray(row)||!Number.isSafeInteger(row[0])||row[0]<=last||
       !Number.isSafeInteger(row[4])||row[4]<0||row[4]<at)throw new Error('discontinuous trace');
    last=row[0];at=row[4];
  }
  const snap={video:{id:'video',ssrc:123},route_id:1};
  const m=displayWindow();
  let i=1, anchor=rows[0][0], windows=0, zero=0, multiple=0, submits=0, calls=0;
  const first=rows[0][4];
  if(at-first>600e6)throw new Error('oversized time span');
  m.observe(anchor);
  m.read(snap,0,true);
  for(let edge=first+1e6;edge<=at;edge+=1e6){
    const start=i;
    while(i<rows.length&&rows[i][4]<=edge){
      m.observe(rows[i++][0]);
    }
    const next=rows[i-1][0], r=m.read(snap,(edge-first)/1000,true);
    if(!r||r.ms!==1000||r.callbacks!==i-start||r.submitted!==next-anchor)
      throw new Error('display window mismatch');
    anchor=next;
    submits+=r.submitted;
    calls+=r.callbacks;
    if(r.callbacks===0)zero++;
    if(r.callbacks<r.submitted)multiple++;
    windows++;
  }
  return {windows,submitted:submits,callbacks:calls,empty:zero,multiple,
          remaining_callbacks:rows.length-i};
}

if(require.main===module){
  const raw=gunzipSync(readFileSync(process.argv[2]),{maxOutputLength:16*1024*1024});
  const seen=new Set();
  for(const line of raw.toString('utf8').trim().split(/\r?\n/)){
    const {run,frames}=JSON.parse(line);
    if(typeof run!=='string'||!(/^[a-f0-9]{12}-(ordinary|calibrated)$/).test(run)||seen.has(run))
      throw new Error('unknown or repeated trace');
    seen.add(run);
    console.log(JSON.stringify({run,...replay(frames)}));
  }
}
module.exports={replay};
