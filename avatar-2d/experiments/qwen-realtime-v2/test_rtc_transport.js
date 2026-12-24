'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {frameStats,bindReceiver}=require('./rtc_transport.js');

test('receiver timing is paired per peer and rolls back on partial support',()=>{
  const track=kind=>({track:{kind},jitterBufferTarget:null});
  const audio=track('audio'),video=track('video'),pc={};
  bindReceiver(pc,audio,60);
  bindReceiver({},video,60);
  assert.equal(audio.jitterBufferTarget,null);
  bindReceiver(pc,video,60);
  assert.deepEqual([audio.jitterBufferTarget,video.jitterBufferTarget],[60,60]);
  const bad=track('video');
  Object.defineProperty(bad,'jitterBufferTarget',{set(){throw Error('unsupported');}});
  bindReceiver(pc,bad,90);
  assert.equal(audio.jitterBufferTarget,60);
  bindReceiver(pc,video,1);
  assert.equal(video.jitterBufferTarget,60);
});

test('callback skips do not count as lost frames and timing resets by peer',()=>{
  const frames=frameStats();
  const tick=(n,t,r)=>frames.observe({presentedFrames:n,presentationTime:t,receiveTime:r,processingDuration:.004});
  tick(10,80,20);tick(13,140,85);
  assert.deepEqual(frames.read(),{callback_skips:2,present_gap_ms:60,receive_gap_ms:65,decode_peak_ms:4});
  tick(14,160,95);
  assert.equal(frames.read().callback_skips,0);
  const next=frameStats();
  next.observe({presentedFrames:33});
  assert.equal(next.read().present_gap_ms,0);
});
