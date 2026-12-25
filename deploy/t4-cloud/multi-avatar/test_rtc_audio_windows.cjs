'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {runInNewContext}=require('node:vm');
const {installAudioWindows}=require('./rtc_audio_windows.cjs');

function harness(){
  let clock=0,calls=0,last;
  const src={id:'LOCAL_AUDIO_SSRC',kind:'audio',type:'inbound-rtp',
    totalSamplesReceived:0,concealedSamples:0,silentConcealedSamples:0,
    packetsLost:0,removedSamplesForAcceleration:0,insertedSamplesForDeceleration:0,
    totalSamplesDuration:0,totalAudioEnergy:0};
  class Base{
    constructor(){this.connectionState='connected';}
    getStats(arg){
      calls++;
      if(arg==='throw')throw Error('unavailable');
      return last=this.report || Promise.resolve(new Map([
        ['a',{...src,timestamp:clock,secret:'PRIVATE'}],['p',{type:'candidate-pair',ip:'ADDRESS'}]]));
    }
  }
  const listeners=new Set();
  const port={addEventListener:(_,h)=>listeners.add(h),removeEventListener:(_,h)=>listeners.delete(h)};
  const mic={context:{state:'running'},meter:{port},remote:{}};
  const video={volume:1,paused:false,muted:false};
  const window={RTCPeerConnection:Base,qwenDemo:{mic,pc:null,ws:{}}};
  const doc={hidden:false,querySelector:()=>video};
  runInNewContext('('+installAudioWindows.toString()+')()',
    {window,document:doc,performance:{now:()=>clock}});
  const pc=window.qwenDemo.pc=new window.RTCPeerConnection();
  function pulse(n){for(let i=0;i<n;i++)for(const fn of listeners)fn({data:i*20});}
  const tick=async(ms=1000,amp=0,extra={})=>{
    clock+=ms;
    src.totalSamplesDuration+=ms/1000;src.totalAudioEnergy+=amp*amp*ms/1000;
    src.totalSamplesReceived+=48*ms;Object.assign(src,extra);
    const r=window.qwenDemo.pc.getStats();assert.equal(r,last);await r;
  };
  return {pc,window,tick,video,mic,doc,listeners,pulse,calls:()=>calls,...window.audioWindows,
    signal:type=>window.audioWindows.signal(type,window.qwenDemo.ws)};
}

test('a boundary survives a cleared test turn, and pulses alone cannot prove speech',async()=>{
  const h=harness();
  await h.tick();await h.tick();
  h.signal('playing');h.pulse(3);await h.tick(1000,.1);
  h.pulse(4);await h.tick(1000,.1,{packetsLost:1,concealedSamples:200,silentConcealedSamples:26});
  h.pulse(2);await h.tick(1000,0,{packetsLost:0});
  h.signal('playback_done');await h.tick();
  h.pulse(3);await h.tick(1000,.02);await h.tick();
  const out=h.stop();
  assert.deepEqual(Array.from(out.rows,x=>x[2]),[1,3,2,4,3,4,1]);
  assert.deepEqual(Array.from(out.rows[2]),[1000,1000,2,1,0,4,100000,48000,1,200,26,0,0,1000]);
  assert.equal(out.rows[3][8],-1);
  assert.equal(out.reads,h.calls());assert.equal(h.listeners.size,0);
  assert.equal(out.starts,1);assert.equal(out.ends,1);
  assert.doesNotMatch(JSON.stringify(out),/PRIVATE|SSRC|ADDRESS/);
});

test('never infer silence from muted, covered, suspended or partial samples',async()=>{
  const h=harness();
  await h.tick();
  h.video.muted=true;await h.tick();
  h.video.muted=false;await h.tick();
  h.doc.hidden=true;await h.tick();h.doc.hidden=false;
  h.mic.context.state='suspended';await h.tick();h.mic.context.state='running';
  await h.tick(1000,0,{silentConcealedSamples:undefined});
  await h.tick(1000,0,{silentConcealedSamples:0});await h.tick(4000);
  await h.tick(1000,0,{concealedSamples:20,silentConcealedSamples:50});
  const out=h.stop();
  assert.equal(out.rows.length,8);
  assert.ok(out.rows.every(x=>x[2]===0));
});

test('new receive stream or peer cannot inherit counters',async()=>{
  const h=harness();
  await h.tick();h.pulse(25);await h.tick(1000,0,{id:'another'});
  await h.tick();const pc=h.window.qwenDemo.pc=new h.window.RTCPeerConnection();
  await h.tick();assert.equal(h.listeners.size,1);
  await h.pc.getStats();pc.connectionState='disconnected';await h.tick();
  pc.connectionState='connected';await h.tick();await h.tick();
  const out=h.stop();
  assert.equal(out.resets,3);assert.equal(out.rows.length,2);
  assert.ok(out.rows.every(x=>x[5]===0));
});

test('rejections, filtered reads and short gaps leave getStats semantics intact',async()=>{
  const h=harness();await h.tick();await h.tick(90);
  await h.pc.getStats('track');
  assert.throws(()=>h.pc.getStats('throw'));
  h.pc.report=Promise.reject(Error('failed'));await assert.rejects(h.pc.getStats());
  h.pc.report=null;
  await h.tick();h.signal('playing');h.signal('interrupted');await h.tick();
  const out=h.stop();
  assert.equal(out.reads,4);assert.equal(out.drops,1);assert.equal(out.resets,1);
  assert.equal(out.interrupts,1);assert.equal(out.rows.length,1);assert.equal(out.rows[0][4],2);
});

test('the output is bounded and cannot acquire new samples after stop',async()=>{
  const h=harness();
  for(let i=0;i<4120;i++)await h.tick(500);
  assert.equal(h.listeners.size,0);
  const out=h.stop();assert.equal(out.truncated,1);assert.equal(out.rows.length,4096);
  assert.equal(out.reads,4097);
});

test('stale socket notices and reply flags from the previous peer are ignored',async()=>{
  const h=harness();await h.tick();
  h.window.audioWindows.signal('playing',{});
  await h.tick();
  h.signal('playing');await h.tick();
  h.window.qwenDemo.pc=new h.window.RTCPeerConnection();
  await h.tick();await h.tick();
  const out=h.stop();
  assert.equal(out.starts,1);assert.equal(out.resets,1);
  assert.deepEqual(Array.from(out.rows,x=>x[2]),[1,3,1]);
});
