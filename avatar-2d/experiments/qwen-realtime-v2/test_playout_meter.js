'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const monitor=require('./performance_monitor.js');
const transport=require('./rtc_transport.js');

function report(t){
  let map=new Map([['codec',{clockRate:48000}]]);
  for(const kind of ['audio','video']){
    const n=kind==='audio'?48000:50;
    map.set(kind,{type:'inbound-rtp',ssrc:n,id:kind,kind,codecId:'codec',
      timestamp:t*1000,framesDecoded:50*t,packetsReceived:t*500,packetsLost:0,bytesReceived:65536*t,
      jitterBufferEmittedCount:n*t,jitterBufferDelay:n*t*.08,
      jitterBufferMinimumDelay:n*t*.05,jitterBufferTargetDelay:n*t*.06,
      silentConcealedSamples:t*24,concealedSamples:t*288,
      removedSamplesForAcceleration:t*3,insertedSamplesForDeceleration:t*28,
      freezeCount:0,totalFreezesDuration:0,framesDropped:0});
  }
  return map;
}
const snap=n=>monitor.snapshot(report(n),n*49);
function peer(){
  const pc={connectionState:'connected',calls:0,stats:null,getStats(){
    this.calls++;
    return this.stats??report(this.calls);
  }};
  for(const kind of ['audio','video']){
    pc[kind]={track:{kind},jitterBufferTarget:null};
    transport.bindReceiver(pc,pc[kind],60,true);
  }
  return pc;
}
function run(t,enabled){
  let tick,visibility,rows=[],config=peer();
  if(enabled)monitor.tracePlayout(config);
  const demo={pc:config,checkRoute:()=>{},wakeState:'waiting',
    ws:{readyState:1,bufferedAmount:0,send:m=>rows.push(JSON.parse(m).metrics)}};
  global.document={hidden:false,addEventListener:(_,f)=>visibility=f,removeEventListener:()=>{}};
  t.mock.method(global,'setInterval',callback=>{tick=callback;return 0;});
  const video={};
  const stop=monitor.watch(demo,video,{},()=>assert.fail('unexpected reconnect'));
  t.after(()=>{try{stop();}finally{delete global.document;}});
  return {demo,video,tick,visibility,rows,pc:config};
}

test('uses deltas and never sends a codec id, track id, buffer total or sample data',()=>{
  const first=snap(11),next=snap(12);
  const v=monitor.playoutWindow(first,next,report(12));
  assert.deepEqual(v,{audio_emitted:48000,audio_buffer_us:80000,audio_minimum_us:50000,
    audio_target_us:60000,video_emitted:50,video_buffer_us:80000,video_minimum_us:50000,
    video_target_us:60000,audio_concealed:288,audio_silent:24,audio_removed:3,
    audio_inserted:28,audio_clock_hz:48000});
  assert.equal(monitor.measure(first,next).audio_buffer_ms,80);
});

test('missing or reset counters never become measurements or carry across streams',()=>{
  for(const patch of [{ssrc:999},{id:'new'},{timestamp:1001},{timestamp:8000}]){
    let b=snap(2);
    Object.assign(b.audio,patch);
    let v=monitor.playoutWindow(snap(1),b,report(2));
    assert.ok(!Object.keys(v).some(k=>k.startsWith('audio_')));
    assert.equal(v.video_emitted,50);
  }
  const y=snap(4);
  Object.assign(y.audio,{jitterBufferEmittedCount:144000,concealedSamples:0,
    removedSamplesForAcceleration:NaN,codecId:'other'});
  Object.assign(y.video,{jitterBufferMinimumDelay:null,jitterBufferTargetDelay:Infinity});
  let v=monitor.playoutWindow(snap(3),y,report(4));
  assert.equal(v.audio_emitted,0);
  assert.equal(v.video_buffer_us,80000);
  for(const k of ['audio_target_us','audio_buffer_us','audio_concealed','audio_silent',
            'audio_removed','audio_clock_hz','video_minimum_us','video_target_us'])assert.ok(!(k in v));
});

test('the meter only reads matched live targets, including failures and overrides',()=>{
  const p=peer();
  assert.equal(transport.receiverHint(p),60);
  p.audio.jitterBufferTarget=120;
  assert.equal(transport.receiverHint(p),undefined);
  assert.equal(p.video.jitterBufferTarget,60);
  Object.defineProperty(p.audio,'jitterBufferTarget',{get:()=>{throw Error('unsupported');}});
  assert.equal(transport.receiverHint(p),undefined);
  assert.equal(transport.receiverHint(peer()),60);
});

test('default path is unchanged even on smart routes and reads stats once per interval',async t=>{
  const p=run(t,false);
  await p.tick();await p.tick();
  assert.equal(p.pc.calls,2);
  const r=p.rows[0];
  assert.equal(r.audio_buffer_ms,80);
  assert.equal(r.playout_target_ms,60);
  for(const k of ['playout_meter','audio_target_us','playout_sequence','playout_idle','audio_concealed'])
    assert.ok(!Object.hasOwn(r,k));
});

test('records idle at the decision, preserves real changes and distinguishes pauses',async t=>{
  const {tick,pc,rows,demo,video}=run(t,true);
  await tick();
  demo.speaking=true;
  pc.stats=report(2);
  pc.stats.get('video').freezeCount=1;
  await tick();
  assert.equal(rows[0].playout_idle,0);
  assert.equal(rows[0].playout_after_ms,60);
  demo.speaking=false;
  pc.stats=report(3);
  pc.stats.get('video').freezeCount=2;
  await tick();
  assert.equal(rows[1].playout_idle,1);
  assert.equal(rows[1].playout_before_ms,60);
  assert.equal(rows[1].playout_after_ms,120);
  assert.equal(rows[1].playout_target_ms,120);
  video.paused=true;
  pc.stats=report(4);
  pc.stats.get('video').freezeCount=2;
  await tick();
  assert.equal(rows[2].playout_playing,0);
  assert.equal(rows[2].playout_before_ms,120);
  assert.equal(rows[2].playout_after_ms,120);
  assert.ok(!('playout_target_ms' in rows[2]));
  assert.deepEqual(rows.map(r=>r.playout_sequence),[2,3,4]);
  assert.equal(pc.calls,4);
});

test('gaps, visibility and peer changes never join unrelated windows',async t=>{
  const {tick,pc,rows,visibility,demo}=run(t,true);
  await tick();await tick();
  demo.ws.bufferedAmount=17000;
  await tick();
  demo.ws.bufferedAmount=0;
  await tick();
  assert.deepEqual(rows.map(r=>r.playout_sequence),[2,4]);
  visibility();
  await tick();
  assert.equal(rows.length,2);
  await tick();
  assert.ok(rows[2].playout_epoch>rows[1].playout_epoch);
  assert.equal(rows[2].playout_sequence,2);
  demo.pc=peer();
  await tick();await tick();
  assert.equal(pc.calls,6);
  assert.equal(demo.pc.calls,2);
  assert.equal(rows.length,4);
  assert.ok(!('playout_meter' in rows[3]));
});

test('optional metric read failures cannot break the normal receiver',async t=>{
  let {tick,pc,rows}=run(t,true);
  await tick();
  pc.stats=report(2);
  Object.defineProperty(pc.stats.get('audio'),'jitterBufferTargetDelay',{get(){throw Error('not available')}});
  await tick();
  assert.equal(rows.length,1);
  assert.equal(rows[0].decoded_fps,50);
  assert.equal(rows[0].playout_after_ms,60);
  assert.ok(!('audio_target_us' in rows[0]));
});
