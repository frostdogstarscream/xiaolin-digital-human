'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {frameStats,bindReceiver,routeAttempt,mediaRoute}=require('./rtc_transport.js');

test('isolated media failure tries UDP relay once and preserves TLS fallback',()=>{
  const config={bundlePolicy:'max-bundle',iceServers:[
    {urls:'turn:example.test?transport=tcp'},{urls:'turns:example.test?transport=tcp'}]};
  const first=mediaRoute(config,1,null,false,true);
  assert.equal(first.iceTransportPolicy,'relay');
  assert.equal(first.bundlePolicy,undefined);
  assert.deepEqual(first.iceServers,[{urls:['turn:example.test?transport=udp']}]);
  assert.deepEqual(mediaRoute(config,2,null,false,true),mediaRoute(config,2,null,false));
  const tls={iceServers:config.iceServers.slice(1)};
  assert.deepEqual(mediaRoute(tls,1,null,false,true).iceServers,tls.iceServers);
  assert.deepEqual(mediaRoute(config,1,'udp',false,true).iceServers,config.iceServers);
});

test('only the first isolated control reconnect can reselect a direct route',()=>{
  const config={iceServers:[{urls:'turns:example.test'}],bundlePolicy:'max-bundle'};
  for(const [i,flag,control,route,expected] of [
    [1,true,true,null,0],[2,true,true,null,2],[1,undefined,true,null,1],
    [1,true,false,null,1],[1,true,true,'udp',1],[0,true,false,null,0]]){
    const attempt=routeAttempt(i,flag,control,route);
    assert.equal(attempt,expected);
    const policy=mediaRoute(config,attempt,route,false);
    assert.equal(policy.iceTransportPolicy,expected?'relay':'all');
    assert.deepEqual(policy.iceServers,config.iceServers);
  }
});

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
