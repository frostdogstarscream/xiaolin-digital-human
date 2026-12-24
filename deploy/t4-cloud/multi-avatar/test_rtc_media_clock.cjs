'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const {sampleClock}=require('./rtc_media_clock.cjs');

function attach({local=true,frameAccess=true}={}){
  let callback,timer,exit,a=[],v=[],state='connected',pc;
  const sources=(kind,fn)=>({track:{kind},getSynchronizationSources:fn});
  const context={
    document:{readyState:'interactive',querySelector:selector=>{
      assert.equal(selector,'#avatar');
      return frameAccess?{requestVideoFrameCallback:fn=>{callback=fn;}}:null;
    }},
    location:{origin:local?'https://127.0.0.1:6445':'https://127.0.0.1:6444'},
    performance:{now:()=>350,timeOrigin:1700000000000},
    setInterval:(fn,ms)=>{assert.equal(ms,8);timer=fn;return 3;},
    clearInterval:i=>{assert.equal(i,3);timer=null;},
    addEventListener:(type,fn)=>{assert.equal(type,'pagehide');exit=fn;}
  };
  context.top=context.window=context;
  context.qwenDemo={};
  function open(){
    pc=context.qwenDemo.pc={get connectionState(){return state;},
      getReceivers:()=>[sources('audio',()=>a),sources('video',()=>v)]};
  }
  open();
  vm.runInNewContext('('+sampleClock.toString()+')()',context);
  return {
    clock:context.mediaClock,
    audio(...args){a=args;timer();},
    video(rtp,...args){
      v=args;
      callback(355,{rtpTimestamp:rtp,presentedFrames:22,presentationTime:348.1,expectedDisplayTime:356.75});
    },
    stop(){exit();assert.equal(timer,null);},
    state(value){state=value;},open
  };
}

test('never observes production entry, even with an existing player',()=>{
  assert.equal(attach({local:false}).clock,undefined);
  assert.equal(attach({frameAccess:false}).clock.errors,1);
});

test('keeps a single level bit and the 24-bit phase, handles epoch and high-resolution clocks',()=>{
  const p=attach();
  const src={rtpTimestamp:0xff000011,timestamp:1700000000340.5,audioLevel:.012,source:54321};
  p.state('connecting');p.audio(src);p.video(src.rtpTimestamp,src);
  assert.equal(p.clock.audio.length+p.clock.video.length,0);
  p.state('connected');p.audio(src);p.audio(src);
  p.audio({...src,timestamp:345,rtpTimestamp:0xff0003d1,audioLevel:.008});
  p.video(src.rtpTimestamp,src);
  const result=JSON.parse(JSON.stringify(p.clock));
  assert.deepEqual(result.audio,[[17,340.5,350,1],[977,345,350,0]]);
  assert.deepEqual(result.video,[[22,348,356.8,17,340.5]]);
  assert.equal(JSON.stringify(result).includes('54321'),false);
  p.stop();
});

test('never substitutes an old or foreign stream',()=>{
  const p=attach(), valid={timestamp:324,rtpTimestamp:200};
  p.audio();p.audio(valid,valid);p.audio({...valid,rtpTimestamp:2**32});
  p.audio({...valid,timestamp:4567});p.audio(valid);
  p.video(201,valid);p.video(200,valid,valid);p.video(null,valid);
  assert.equal(p.clock.audio.length,1);
  assert.equal(p.clock.invalid,4);
  assert.equal(p.clock.missing,2);
  assert.equal(p.clock.video[0][4],null);
  p.open();p.audio({...valid,rtpTimestamp:201});p.video(200,valid);
  assert.equal(p.clock.changed,1);
  assert.equal(p.clock.audio.length,1);
  assert.equal(p.clock.video.length,2);
});

test('bounds the trace and marks overflow',()=>{
  const p=attach();
  for(let i=0;i<6002;i++)p.audio({timestamp:325,rtpTimestamp:960*i});
  assert.equal(p.clock.overflow,2);
  assert.equal(p.clock.audio.length,6000);
});
