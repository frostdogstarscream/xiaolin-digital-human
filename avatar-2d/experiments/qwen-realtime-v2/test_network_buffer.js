const {trialBuffer}=require('./performance_monitor.js');
const assert=require('node:assert/strict'), test=require('node:test');

function pair(){
  const receivers=['audio','video'].map(kind=>({track:{kind},jitterBufferTarget:null}));
  return {getReceivers:()=>receivers};
}
test('candidate buffer experiment needs an explicit authenticated validation response',()=>{
  const pc=pair();
  assert.throws(()=>trialBuffer(pc,{validation:false}));
  assert.ok(pc.getReceivers().every(r=>r.jitterBufferTarget===null));
  pc.getReceivers().pop();
  assert.throws(()=>trialBuffer(pc,{validation:true}));
});
test('paired target backs off after two consecutive congested windows only',()=>{
  const pc=pair(),probe=trialBuffer(pc,{validation:true});
  assert.ok(pc.getReceivers().every(r=>r.jitterBufferTarget===40));
  for(const rtt_ms of [145,40,220])probe.observe({rtt_ms});
  assert.ok(probe.active);
  probe.observe({video_lost:1});
  assert.ok(!probe.active);
  assert.ok(pc.getReceivers().every(r=>r.jitterBufferTarget===null));
});
test('freeze, audio loss, or no decode immediately restores both original target values',()=>{
  for(const row of [{freezeCount:1},{framesDecoded:0},{audio_lost:1}]){
    const pc=pair();
    pc.getReceivers()[0].jitterBufferTarget=70;
    const probe=trialBuffer(pc,{validation:true});
    probe.observe(row);
    assert.deepEqual(pc.getReceivers().map(r=>r.jitterBufferTarget),[70,null]);
    probe.observe({framesDecoded:25});
    assert.equal(probe.active,false);
  }
});
