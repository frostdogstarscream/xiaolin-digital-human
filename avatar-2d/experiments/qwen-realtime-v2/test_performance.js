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

test('a missing timestamp cannot poison the next valid recovery window',()=>{
  const plan=recoveryPlan(true);
  const prior=sample(1),curr=sample(2);
  curr.video.framesDecoded=prior.video.framesDecoded;
  delete curr.video.timestamp;
  const row=measure(prior,curr);
  plan.observe(row,1000,true);
  const series=[2,3,4].map(n=>{
    const r={window_ms:1000,framesDecoded:0};
    plan.observe(r,n*1000,true);
    return r;
  });
  assert.equal(series.at(-1).recover_stream,1);
  assert.equal(row,null);
});

test('stale or unidentified video counters cannot generate a stall or a rate',()=>{
  for(const bad of [undefined,null,NaN,Infinity,'1000']){
    const a=sample(1),b=sample(2);
    a.video.timestamp=bad;
    assert.equal(measure(a,b),null);
  }
  for(const [key,value]of [['id',undefined],['id',''],['ssrc',undefined],['ssrc',-1]]){
    const a=sample(1),b=sample(2);
    a.video[key]=b.video[key]=value;
    assert.equal(measure(a,b),null);
  }
});

test('estimates are specific to a stable audio and video pair',()=>{
  const a=sample(1),b=sample(2);
  b.video.estimatedPlayoutTimestamp=1000;
  b.audio.estimatedPlayoutTimestamp=1024;
  assert.equal(measure(a,b).av_estimate_ms,24);
  for(const change of [v=>v.audio.ssrc++,v=>v.audio.id='replacement',v=>delete v.audio,
                       v=>delete v.audio.timestamp,v=>v.audio.estimatedPlayoutTimestamp='1000']){
    const previous=sample(1);
    change(previous);
    if(previous.audio?.estimatedPlayoutTimestamp)b.audio.estimatedPlayoutTimestamp='1024';
    const row=measure(previous,b);
    assert.equal(row?.decoded_fps,50);
    assert.equal(row.av_estimate_ms,undefined);
  }
});

test('a corrupt interval never survives a reset as a non-finite stall counter',()=>{
  for(const window_ms of [undefined, null, NaN, Infinity, '1000']){
    const plan=recoveryPlan(true);
    const bad={window_ms,framesDecoded:0};
    plan.observe(bad,0,true);
    assert.deepEqual(bad,{window_ms,framesDecoded:0});
    const good={window_ms:1000,framesDecoded:0};
    plan.observe(good,1000,true);
    assert.equal(good.stall_ms,1000);
  }
});
