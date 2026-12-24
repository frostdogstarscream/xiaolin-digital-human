'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {replay}=require('./rtc_playout_replay.cjs');
const observed={route_id:3,rtt_ms:300,window_ms:1000,framesDecoded:50,audio_buffer_ms:370,video_buffer_ms:180};
test('eligibility and real observed switches are separate from hypothetical idle operation',()=>{
  const rows=[{...observed,window:1,playout_target_ms:60},{...observed,window:2,playout_target_ms:120},
    {...observed,window:3,playout_target_ms:120,freezeCount:1,video_lost:1}];
  const baseline=JSON.stringify(rows);
  assert.deepEqual(replay(rows),{windows:3,paired:3,tcp:3,eligible:2,with_loss:1,first:2,
    at_observed_switch:1,target_if_idle:2,first_freeze:3,freezes:1});
  assert.equal(JSON.stringify(rows),baseline);
  assert.equal(replay(rows.slice(0,1)).eligible,0);
});
test('unknown route or absent measurements cannot qualify',()=>{
  for(const extra of [{route_id:undefined},{route_id:2},{video_buffer_ms:undefined}]){
    const row={...observed,...extra,playout_eligible:1,playout_target_ms:240};
    const result=replay([row,row]);
    assert.equal(result.eligible,0);
    assert.equal(result.target_if_idle,0);
  }
});
