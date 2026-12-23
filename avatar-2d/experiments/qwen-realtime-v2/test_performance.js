const {test}=require('node:test');
const assert=require('node:assert/strict');
const {measure,snapshot,recoveryPlan,idle,watch}=require('./performance_monitor.js');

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

test('no reported freezeCount required, idle reconnect has a cross-peer cooldown',()=>{
  const plan=recoveryPlan();
  function tick(now){
    const row={window_ms:1000,framesReceived:50,framesDecoded:0,freezeCount:0};
    plan.observe(row,now,true);
    return row;
  }
  for(let n=1;n<=7;n++){
    const row=tick(n*1000);
    assert.equal(row.can_refresh,1);
    assert.equal(!!row.recover_stream,n===4);
    assert.equal(!!row.reconnect_idle,n===7);
  }
  plan.reset();
  for(let n=8;n<=66;n++)assert.ok(!tick(n*1000).reconnect_idle);
  assert.equal(tick(67000).reconnect_idle,1);
});

test('discontinuities and healthy windows clear stall age; unavailable stats are not stalls',()=>{
  const plan=recoveryPlan();
  for(const reset of [null,{window_ms:1000},{window_ms:3000,framesDecoded:0},
      {window_ms:1000,framesDecoded:50}]){
    for(let i=1;i<=3;i++){
      const row={window_ms:1000,framesDecoded:0};
      plan.observe(row,i*1000,true);
      assert.equal(row.stall_ms,i*1000);
      assert.ok(!row.recover_stream);
    }
    plan.observe(reset,4000,true);
    assert.ok(!reset?.stall_ms);
  }
});

test('presentation stalls recover only between turns',()=>{
  assert.equal(idle({}),true);
  for(const demo of [{speaking:true},{thinking:true},{coordinating:true},{userSpeaking:true},
      {wakeState:'checking'},{mic:{},micDb:-22}]){
    const plan=recoveryPlan();
    assert.equal(idle(demo),false);
    for(let n=1;n<=10;n++){
      const row={window_ms:1000,framesDecoded:50,presented_fps:0};
      plan.observe(row,n*1000,idle(demo));
      assert.equal(row.stall_ms,n*1000);
      assert.ok(!row.recover_stream&&!row.reconnect_idle);
    }
  }
});

test('hidden and paused frames never recover; rebind the original track pair before fallback',async t=>{
  let tick,visibility,n=0,rebound=0,reconnects=0;
  global.document={hidden:false,addEventListener:(_,cb)=>visibility=cb,removeEventListener:()=>{}};
  global.MediaStream=class {constructor(tracks){this.tracks=tracks} getTracks(){return this.tracks}};
  t.after(()=>{delete global.document;delete global.MediaStream;});
  t.mock.method(global,'setInterval',fn=>{tick=fn;return 123});
  const tracks=[{kind:'audio'},{kind:'video'}];
  const video={srcObject:new MediaStream(tracks),play:async()=>{rebound++}};
  const pc={connectionState:'connected',getStats:async()=>new Map([['v',{
    id:'video',ssrc:1,type:'inbound-rtp',kind:'video',timestamp:1000*++n,
    framesDecoded:521,framesReceived:n*50,packetsReceived:100*n}]])};
  const stop=watch({pc},video,{},()=>reconnects++);
  for(let i=0;i<4;i++)await tick();
  document.hidden=true;visibility();
  for(let i=0;i<8;i++)await tick();
  document.hidden=false;visibility();video.paused=true;
  for(let i=0;i<8;i++)await tick();
  video.paused=false;
  for(let i=0;i<3;i++)await tick();
  assert.equal(rebound,0);
  await tick();
  assert.equal(rebound,1);
  assert.equal(video.srcObject.getTracks(),tracks);
  assert.equal(reconnects,0);
  for(let i=0;i<3;i++)await tick();
  assert.equal(reconnects,1);
  stop();
});
