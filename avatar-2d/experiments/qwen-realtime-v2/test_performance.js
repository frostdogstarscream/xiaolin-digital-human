const {test}=require('node:test');
const assert=require('node:assert/strict');
const {measure,snapshot}=require('./performance_monitor.js');

function sample(t,ssrc=8){
  const rows=new Map([
    ['t',{type:'transport',selectedCandidatePairId:'selected'}],
    ['other',{currentRoundTripTime:.900}],
    ['selected',{currentRoundTripTime:.023}],
  ]);
  for(const kind of ['audio','video']){
    rows.set(kind,{type:'inbound-rtp',kind,id:kind,ssrc,timestamp:1000*t,
      bytesReceived:50000*t,packetsLost:2*t,packetsReceived:100*t,
      jitterBufferDelay:.4*t,jitterBufferEmittedCount:50*t,framesDecoded:50*t});
  }
  return snapshot(rows,49*t);
}

test('measures deltas and selected pair only',()=>{
  const x=measure(sample(8),sample(9));
  assert.equal(x.audio_buffer_ms,8);
  assert.equal(x.video_kbps,400);
  assert.equal(x.video_received,100);
  assert.equal(x.audio_lost,2);
  assert.equal(x.rtt_ms,23);
  assert.equal(x.decoded_fps,50);
  assert.equal(x.presented_fps,49);
});
test('new SSRC, stalled timestamps and hidden tab gaps start new windows',()=>{
  for(const b of [sample(2,9),sample(1),sample(8)])
    assert.equal(measure(sample(1),b),null);
});
test('unsupported callback is distinct from zero presented frames',()=>{
  const a=sample(1),b=sample(2);
  b.presented=undefined;
  b.video.framesDecoded=a.video.framesDecoded;
  assert.equal(measure(a,b).framesDecoded,0);
  assert.ok(!Object.hasOwn(measure(a,b),'presented_fps'));
  b.presented=a.presented;
  assert.equal(measure(a,b).presented_fps,0);
});
