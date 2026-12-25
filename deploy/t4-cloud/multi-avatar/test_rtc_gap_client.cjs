'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {validate}=require('./rtc_gap_client.cjs');
const transport=require(fs.existsSync(path.join(__dirname,'rtc_transport.js'))?
  './rtc_transport.js':'../../../avatar-2d/experiments/qwen-realtime-v2/rtc_transport.js');

function harness(){
  const pc={},audio={track:{kind:'audio'},jitterBufferTarget:null},
    video={track:{kind:'video'},jitterBufferTarget:null};
  for(const track of [audio,video])transport.bindReceiver(pc,track,60,true);
  return (changes={},quiet=true,graded=true,bursts=true)=>{
    const row={window_ms:1000,framesDecoded:49,route_id:2,audio_lost:0,video_lost:0,
      receive_gap_ms:270,present_gap_ms:202,audio_buffer_ms:121,video_buffer_ms:58,freezeCount:1,
      rtt_ms:1,...changes};
    transport.observeBuffer(pc,row,quiet,graded,bursts);
    assert.equal(audio.jitterBufferTarget,video.jitterBufferTarget);
    return video.jitterBufferTarget;
  };
}

test('an idle UDP gap can align at 120 only under the registered conditions',()=>{
  assert.equal(harness()(),120);
  assert.equal(harness()({route_id:1}),120);
  assert.equal(harness()({},true,true,false),90);
  assert.equal(harness()({},true,true,'yes'),90);
  assert.equal(harness()({},true,false),60);
  assert.equal(harness()({},false),60);
  for(const patch of [{route_id:3},{route_id:0},{audio_lost:1},{video_lost:1},
      {audio_buffer_ms:119},{audio_buffer_ms:Infinity},{audio_buffer_ms:undefined},
      {video_buffer_ms:undefined},{video_buffer_ms:null},{video_buffer_ms:62},{video_buffer_ms:90,audio_buffer_ms:160},
      {present_gap_ms:119},{receive_gap_ms:219},{receive_gap_ms:Infinity},{present_gap_ms:Infinity}])assert.equal(harness()(patch),90);
});

test('a quiet stream recovers at the original six samples and active speech defers the change',()=>{
  const watch=harness(),clean={freezeCount:0,present_gap_ms:20,receive_gap_ms:20};
  assert.equal(watch(),120);
  for(let n=0;n<5;n++)assert.equal(watch(clean),120);
  assert.equal(watch(clean,false),120);
  assert.equal(watch(clean),60);
});

test('no extra driver settings or alternative schedules',()=>{
  for(const arm of ['A','B'])for(const schedule of ['clean','once','cluster','spaced'])validate({arm,schedule});
  for(const bad of [null,{}, {arm:'A',schedule:'other'},{arm:1,schedule:'clean'},
                    {arm:'B',schedule:'once',extra:true}])assert.throws(()=>validate(bad));
});
