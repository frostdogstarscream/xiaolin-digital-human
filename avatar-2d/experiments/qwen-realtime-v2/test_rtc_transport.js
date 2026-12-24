'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {frameStats,bindReceiver,routeAttempt,mediaRoute,observeBuffer}=require('./rtc_transport.js');

test('sustained jitter raises both targets only at idle and restores after six quiet windows',()=>{
  const pc={}, tracks=['audio','video'].map(kind=>({track:{kind},jitterBufferTarget:null}));
  for(const r of tracks)bindReceiver(pc,r,60,true);
  const observe=(rtt_ms,quiet=true)=>{
    const row={rtt_ms,window_ms:1000,framesDecoded:50};
    observeBuffer(pc,row,quiet);
    return row.playout_target_ms;
  };
  assert.equal(observe(200),60);
  assert.equal(observe(220,false),60);
  assert.equal(observe(240),120);
  assert.deepEqual(tracks.map(r=>r.jitterBufferTarget),[120,120]);
  for(let i=0;i<5;i++)assert.equal(observe(20),120);
  assert.equal(observe(20,false),120);
  assert.equal(observe(20),60);
  tracks[0].jitterBufferTarget=90;
  observe(220);
  assert.equal(observe(250),undefined);
  assert.deepEqual(tracks.map(r=>r.jitterBufferTarget),[90,60]);
});

test('unflagged and unrelated peers ignore playout changes, failed pair restores prior targets',()=>{
  for(const enabled of [true,false]){
    const pc={},audio={track:{kind:'audio'},jitterBufferTarget:null};
    const video={track:{kind:'video'},get jitterBufferTarget(){return 60;},
      set jitterBufferTarget(x){if(x!==60)throw Error('rejected');}};
    for(const r of [audio,video])bindReceiver(pc,r,60,enabled);
    const row={freezeCount:1,framesDecoded:30,window_ms:1000};
    observeBuffer(pc,row,true);
    assert.equal(row.playout_target_ms,enabled?60:undefined);
    observeBuffer({},row,true);
    observeBuffer(pc,row,true);
    assert.equal(audio.jitterBufferTarget,60);
    assert.equal(video.jitterBufferTarget,60);
  }
});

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
