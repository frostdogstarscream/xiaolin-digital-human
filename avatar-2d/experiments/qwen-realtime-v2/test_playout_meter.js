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

const continuity=row=>['freeze_first','freeze_total','freeze_total_ms','feedback_withheld']
  .map(k=>row[k]);
function counts(t,freezeCount,totalFreezesDuration,extra={}){
  const map=report(t);
  Object.assign(map.get('video'),{freezeCount,totalFreezesDuration,...extra});
  return map;
}

test('disabled meter preserves the original fields and never requests extra stats',async t=>{
  const {tick,pc,rows}=run(t,false);
  await tick();
  pc.stats=counts(2,3,.799);
  await tick();
  assert.deepEqual(continuity(rows[0]),Array(4).fill(undefined));
  assert.equal(rows[0].freezeCount,3);
  assert.equal(rows[0].freeze_ms,799);
  assert.equal(pc.calls,2);
  assert.equal(rows.length,1);
});

test('two unsent feedback intervals survive without inflating the current window',async t=>{
  const {tick,pc,rows,demo}=run(t,true);
  await tick();await tick();
  assert.deepEqual(continuity(rows[0]),[2,0,0,0]);
  demo.ws.bufferedAmount=16384;
  pc.stats=counts(3,2,.5954);
  await tick();
  demo.ws.readyState=3;
  demo.ws.bufferedAmount=0;
  pc.stats=counts(4,3,.7998);
  await tick();
  demo.ws.readyState=1;
  pc.stats=counts(5,3,.7998);
  await tick();
  assert.deepEqual(rows.map(x=>x.playout_sequence),[2,5]);
  // 595 + 204, equal to the sum of rounded individual windows.
  assert.deepEqual(continuity(rows[1]),[2,3,799,2]);
  assert.equal(rows[1].freezeCount,0);
  assert.equal(rows[1].freeze_ms,0);
  assert.equal(pc.calls,5);
  for(const k of ['id','ssrc','last','timestamp','totalFreezesDuration'])
    assert.equal(Object.hasOwn(rows[1],k),false);
});

test('withheld first window is counted, visibility creates a fresh baseline',async t=>{
  const {tick,pc,rows,demo,visibility}=run(t,true);
  await tick();
  demo.ws.bufferedAmount=18000;
  pc.stats=counts(2,1,.223);
  await tick();
  demo.ws.bufferedAmount=0;
  pc.stats=counts(3,2,.426);
  await tick();
  assert.deepEqual(continuity(rows[0]),[2,2,426,1]);
  visibility();
  pc.stats=counts(4,5,1);
  await tick();
  pc.stats=counts(5,5,1);
  await tick();
  assert.ok(rows[1].playout_epoch>rows[0].playout_epoch);
  assert.deepEqual(continuity(rows[1]),[2,0,0,0]);
});

test('receiver and stats counter resets break the sum, even on the same connection',async t=>{
  const {tick,pc,rows}=run(t,true);
  await tick();
  pc.stats=counts(2,3,.799);
  await tick();
  pc.stats=counts(3,0,0,{ssrc:80});
  await tick();
  pc.stats=counts(4,1,.2,{ssrc:80});
  await tick();
  assert.deepEqual(continuity(rows.at(-1)),[4,1,200,0]);
  pc.stats=counts(5,0,0,{ssrc:80});
  await tick();
  assert.equal(rows.at(-1).freeze_first,undefined);
  pc.stats=counts(6,1,.3,{ssrc:80});
  await tick();
  assert.deepEqual(continuity(rows.at(-1)),[6,1,300,0]);
  assert.equal(pc.calls,6);
});

test('missing counters, failed reads and invalid timestamps never look like measured zero',async t=>{
  const {tick,pc,rows}=run(t,true);
  await tick();
  pc.stats=counts(2,0,NaN);
  await tick();
  pc.stats=counts(3,2,.800);
  await tick();
  assert.ok(rows.every(r=>!('freeze_total'in r)));
  pc.stats=counts(4,3,1);
  await tick();
  assert.deepEqual(continuity(rows.at(-1)),[4,1,200,0]);
  const sent=rows.length;
  pc.stats=counts(5,3,1,{timestamp:NaN});
  await tick();
  pc.stats=counts(6,3,1);
  await tick();
  // Neither side of the invalid timestamp can form a measured window.
  assert.equal(rows.length,sent);
  pc.stats=counts(7,3,1);
  await tick();
  assert.deepEqual(continuity(rows.at(-1)),[7,0,0,0]);
  pc.stats={values(){throw new Error('failed read');}};
  await tick();
  pc.stats=counts(9,4,1.5);
  await tick();
  pc.stats=counts(10,4,1.5);
  await tick();
  assert.deepEqual(continuity(rows.at(-1)),[10,0,0,0]);
});

function frame(n,p,r=undefined,d=.002){
  return {presentedFrames:n,presentationTime:p,receiveTime:r,processingDuration:d,
    rtpTimestamp:123456789,mediaTime:98765};
}

test('pair trace uses one pair even when the two window maxima disagree',()=>{
  const m=monitor.framePairs();
  for(const v of [frame(100,2000,1700),frame(101,2020,1950),frame(102,2190,1970)])m.observe(v);
  const row=m.read();
  assert.deepEqual(row,{callbacks:3,intervals:2,invalid:0,gaps:1,overflow:0,
    events:[[3,1,170000,20000,2000]]});
  assert.equal(JSON.stringify(row).includes('123456789'),false);
  m.observe(frame(103,2310,2110));
  assert.deepEqual(m.read().events,[[1,1,120000,140000,2000]]);
  m.reset();
  m.observe(frame(106,2600,2560));
  assert.equal(m.read().gaps,0);
});

test('pair trace distinguishes callback skips, empty samples and clock resets',()=>{
  const m=monitor.framePairs();
  [frame(10,100,30),frame(12,250,140),frame(13,450,135),frame(14,600,650),
   frame(15,720,700,NaN),frame(14,820),frame(15,810),frame(16,NaN),
   frame(17,1300,1200)].forEach(v=>m.observe(v));
  const r=m.read();
  assert.equal(r.invalid,3);
  assert.equal(r.gaps,4);
  assert.deepEqual(r.events.map(v=>v[3]),[null,null,null,null]);
  assert.equal(r.events.at(-1)[4],null);
  assert.deepEqual(m.read(),{callbacks:0,intervals:0,invalid:0,gaps:0,overflow:0,events:[]});
});

test('pair trace has a hard event budget and explicit overflow',()=>{
  const m=monitor.framePairs();
  for(let j=1;j<14;j++)m.observe(frame(j,j*130,j*130-10));
  const a=m.read();
  assert.equal(a.gaps,12);
  assert.equal(a.events.length,8);
  assert.equal(a.overflow,4);
  assert.ok(JSON.stringify(a).length<512);
  assert.equal(m.read().overflow,0);
});

test('paired diagnostics do not add stats requests or change the receiver policy',async t=>{
  const p=run(t,false);
  let cb;
  monitor.tracePlayout(p.pc,true);
  p.video.requestVideoFrameCallback=f=>{cb=f;return 1;};
  p.video.cancelVideoFrameCallback=()=>{};
  await p.tick();
  cb(0,frame(1,200,120));
  cb(0,frame(2,400,355));
  await p.tick();
  assert.deepEqual(p.rows[0].frame_pairs.events,[[2,1,200000,235000,2000]]);
  const baseline=peer(),control={...p.rows[0]};
  delete control.frame_pairs;
  delete control.playout_target_ms;
  transport.observeBuffer(baseline,control,true,true);
  assert.equal(p.rows[0].playout_target_ms,control.playout_target_ms);
  assert.equal(p.pc.calls,2);
  p.video.paused=true;
  cb(0,frame(3,650,640));
  await p.tick();
  assert.equal(p.rows.at(-1).frame_pairs,undefined);
  p.video.paused=false;
  cb(0,frame(4,1100,1080));
  await p.tick();
  assert.equal(p.rows.at(-1).frame_pairs.gaps,0);
  const stale=cb;
  p.visibility();await p.tick();
  stale(0,frame(5,1550,1520));
  cb(0,frame(6,1900,1880));
  await p.tick();
  assert.equal(p.rows.at(-1).frame_pairs.callbacks,1);
  assert.equal(p.rows.at(-1).frame_pairs.gaps,0);
});

test('the original playout meter does not enable pairing',async t=>{
  const p=run(t,true);
  await p.tick();await p.tick();
  assert.equal(p.rows[0].playout_meter,1);
  assert.equal(p.rows[0].frame_pairs,undefined);
});
