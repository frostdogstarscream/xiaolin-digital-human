'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');
const {observeDisplay} = require('./rtc_display_probe.cjs');

function setup(){
  let vf,raf,stamp=10,frameNo=0,attached,current=true,hidden=false,throwing=false;
  const video={
    requestVideoFrameCallback(fn){vf=fn;return 1;},
    cancelVideoFrameCallback(id){assert.equal(id,1);vf=null;},
    getVideoPlaybackQuality(){
      if (throwing) throw Error('No test counters');
      return {totalVideoFrames:frameNo,droppedVideoFrames:0};
    }
  };
  const gated={
    performance:{now:()=>stamp},
    document:{readyState:'loading',get hidden(){return hidden;},
      addEventListener(type,fn){attached=fn;},
      removeEventListener(type,fn){assert.equal(fn,attached);attached=null;},
      getElementById:id=>id==='avatar' && current ? video:null},
    requestAnimationFrame(cb){raf=cb;return 2;},
    cancelAnimationFrame(id){assert.equal(id,2);raf=null;}
  };
  gated.top=gated.window=gated;
  const src='('+observeDisplay.toString()+')()';
  vm.runInNewContext(src,gated);
  vm.runInNewContext(src,gated);
  attached();
  return {
    tick(rtpTimestamp) {
      stamp+=20;
      vf(stamp,{rtpTimestamp,presentedFrames:++frameNo,presentationTime:stamp-0.6,
        expectedDisplayTime:stamp+5,mediaTime:100,captureTime:321});
      raf(stamp);
    },
    setBad(){throwing=true;hidden=true;current=false;},
    finish(){
      const report=gated.readTrialDisplay();
      assert.equal(vf,null);assert.equal(raf,null);
      assert.equal(gated.readTrialDisplay().frames.length,report.frames.length);
      return JSON.parse(JSON.stringify(report));
    }
  };
}

test('playback probe records only numeric deltas including a uint32 wrap',()=>{
  const page=setup();
  for(const tick of [2**32-500,1300,4900,undefined,6700]) page.tick(tick);
  const r=page.finish();
  assert.deepEqual(r.frames.map(x=>x[8]),[null,1800,3600,null,null]);
  assert.equal(r.frames[0].length,9);
  assert.deepEqual(r.frames[0].slice(0,8),[1,29400,35000,30000,30000,1,0,0]);
  assert.equal(r.refresh.length,5);
  assert.equal(r.attached,true);
  assert.equal(r.errors,0);
});

test('counter failures, hidden frames and player swaps are visible',()=>{
  const page=setup();page.setBad();page.tick(400);
  const r=page.finish();
  assert.deepEqual([r.errors,r.hidden,r.attached],[1,1,false]);
  assert.equal(r.frames[0][5],null);
});
