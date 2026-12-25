'use strict';

// Input contains relative clocks and the original count. No media, names or IDs.
// The two meter events may share a rounded wall time but are distinct samples.
const assert = require('node:assert/strict');

function replay(Capture, data){
  const counts={total:0,early:0,tied:0,after:0,insufficient:0,primary:0};
  for(const times of data){
    assert.equal(times.length,6);
    assert.ok(times.every(v=>Number.isSafeInteger(v)&&v>=0));
    const [play,first,second,done,checked,count]=times;
    assert.ok(first<=second&&done<=checked);
    assert.ok(count<2?checked<=second:checked>=second);
    const observations=[];
    for(const enabled of [false,true]){
      const log=[];
      const l=new Capture.TurnLatency(row=>log.push(row));
      if(enabled)l.wakeDelivery=new Capture.WakeDelivery();
      const base=100+play, id='test';
      const signal=(type,t,props={})=>l.event({type,response_id:id,...props},t,t);
      l.input(-4,10,-20,10);
      signal('wake_state',90,{state:'checking'});
      signal('wake_detected',100);
      signal('response_started',100);
      signal('playing',base,{timing:{source:'welcome',model:'fixture',avatar_id:'test'},pcm_to_play_ms:play});
      const events=[
        [first,()=>l.output(base+first,base+first)],
        [second,()=>l.output(base+Math.max(first+0.01,second),base+second)],
        [done,()=>signal('playback_done',base+done)]
      ];
      for(const [,fn] of events.sort((a,b)=>a[0]-b[0]))fn();
      observations.push(log);
      if(enabled){
        const result=l.wakeDelivery.read(base+Math.max(checked,second));
        assert.equal(result.pending,null);
        assert.equal(result.dropped,0);
        assert.deepEqual(result.events,[{firstMs:first,secondMs:second,doneMs:done,
          firstMinusDoneMs:first-done,reason:'observed'}]);
      }
    }
    assert.deepEqual(observations[0],observations[1]);
    counts.total++;
    counts.primary+=observations[0].length;
    counts[first>done?'after':first<done?'early':'tied']++;
    if(count<2)counts.insufficient++;
  }
  return counts;
}

if(require.main===module){
  const Capture=require('./capture_session.js');
  const data=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
  console.log(JSON.stringify(replay(Capture,data)));
}
module.exports=replay;
