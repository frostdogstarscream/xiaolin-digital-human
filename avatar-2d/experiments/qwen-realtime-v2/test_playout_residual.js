'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {residualDelay,residualLabel,watch,tracePlayout}=require('./performance_monitor.js');

function windowRow(n,patch={}){
  return Object.freeze({route_id:3,window_ms:1000,freezeCount:+(n===1),freeze_ms:0,
    video_buffer_ms:240,audio_buffer_ms:67,framesDecoded:49,...patch});
}

test('only an uninterrupted delayed run immediately following a freeze is labelled',()=>{
  const m=residualDelay();
  for(let n=1;n<=3;n++)assert.equal(m.observe(windowRow(n),n),undefined);
  const reading=m.observe(windowRow(4,{video_buffer_ms:551}),4);
  assert.deepEqual(reading,{video:551,audio:67,duration:3000});
  assert.match(residualLabel(reading),/视频 551 ms · 音频 67 ms/);
  assert.equal(residualLabel(m.observe(windowRow(5,{video_buffer_ms:239}),5)),'');
  for(let n=6;n<12;n++)assert.equal(m.observe(windowRow(n),n),undefined);
});

test('a second trigger restarts the clock even without an emission on either track',()=>{
  const m=residualDelay();
  for(let n=1;n<=4;n++)m.observe(windowRow(n),n);
  assert.equal(m.observe(windowRow(5,{freeze_ms:100,framesDecoded:0,audio_buffer_ms:null}),5),undefined);
  for(let n=6;n<=8;n++)assert.equal(m.observe(windowRow(n,{window_ms:800}),n),undefined);
  assert.equal(m.observe(windowRow(9,{window_ms:500}),9).duration,2900);
  m.reset();
  for(let n=10;n<15;n++)assert.equal(m.observe(windowRow(n),n),undefined);
});

test('missing, out of sequence, unrelated and invalid windows break continuity',()=>{
  for(const change of [null,{route_id:1},{route_id:9},{video_buffer_ms:NaN},{framesDecoded:0},
      {audio_buffer_ms:undefined},{freezeCount:true},{window_ms:499},{window_ms:1801},{freeze_ms:Infinity}]){
    const m=residualDelay();
    m.observe(windowRow(1),1);m.observe(windowRow(2),2);
    assert.equal(m.observe(change&&windowRow(3,change),3),undefined);
    for(let n=4;n<10;n++)assert.equal(m.observe(windowRow(n),n),undefined);
  }
  for(const at of [2,4,0,1.2]){
    const m=residualDelay();
    m.observe(windowRow(1),1);m.observe(windowRow(2),2);
    assert.equal(m.observe(windowRow(3),at),undefined);
    assert.equal(m.observe(windowRow(4),4),undefined);
  }
});

function report(n){
  const stats=new Map([
    ['t',{type:'transport',selectedCandidatePairId:'p'}],
    ['p',{localCandidateId:'l',currentRoundTripTime:.022}],
    ['l',{candidateType:'relay',relayProtocol:'tcp'}]]);
  for(const kind of ['audio','video']){
    const frames=kind==='video'?50:48000;
    stats.set(kind,{type:'inbound-rtp',id:kind,kind,ssrc:frames,timestamp:n*1000,
      bytesReceived:25000*n,packetsReceived:100*n,packetsLost:0,framesDecoded:50*n,
      jitterBufferEmittedCount:frames*n,jitterBufferDelay:frames*n*(kind==='video' ? .6 : .4),
      freezeCount:n>=2?1:0,totalFreezesDuration:n>=2 ? .4 : 0});
  }
  return stats;
}

function harness(t){
  global.document={hidden:false,addEventListener(){},removeEventListener(){}};
  let tick;
  t.mock.method(global,'setInterval',fn=>{tick=fn;return 0;});
  const rows=[],label={},video={srcObject:{}},demo={checkRoute(){},ws:{readyState:1,bufferedAmount:0,
    send(s){rows.push(JSON.parse(s).metrics);}}};
  function bind(meter=true){
    const peer=demo.pc={connectionState:'connected',calls:0,getStats(){return report(++this.calls);}};
    if(meter)tracePlayout(peer);
    return peer;
  }
  const stop=watch(demo,video,label,()=>assert.fail('unexpected reconnect'));
  t.after(()=>{stop();delete global.document;});
  return {bind,rows,label,demo,video,stop,async step(n){for(let i=0;i<n;i++)await tick();}};
}

test('the opt-in label uses existing reads only and never extends network messages',async t=>{
  const h=harness(t),pc=h.bind();
  await h.step(4);assert.doesNotMatch(h.label.textContent,/冻结后/);
  await h.step(1);assert.match(h.label.textContent,/冻结后.*视频 600 ms · 音频 400 ms/);
  assert.equal(pc.calls,5);
  assert.equal(h.rows.length,4);
  for(const row of h.rows){
    assert.equal(row.playout_meter,1);
    assert.equal(row.framesDecoded,50);
    assert.ok(!Object.keys(row).some(key=>/residual|duration|delayed/.test(key)));
  }
  h.video.paused=true;await h.step(1);
  assert.doesNotMatch(h.label.textContent,/冻结后/);
  h.video.paused=false;await h.step(4);assert.doesNotMatch(h.label.textContent,/冻结后/);
  h.bind(false);await h.step(6);
  assert.doesNotMatch(h.label.textContent,/冻结后/);
  h.stop();assert.equal(h.label.textContent,'');
});

test('replacing the route, stream or control discards the old delay segment',async t=>{
  const h=harness(t);
  for(const mode of ['control','source','peer','role','route','ssrc','track','missing']){
    const pc=h.bind();
    await h.step(5);assert.match(h.label.textContent,/冻结后/);
    if(mode==='control')h.demo.ws={...h.demo.ws};
    else if(mode==='source')h.video.srcObject={};
    else if(mode==='peer')h.bind();
    else if(mode==='role')h.demo.avatarId='amber';
    else pc.getStats=()=>{
      const data=report(++pc.calls);
      if(mode==='route')data.get('l').relayProtocol='udp';
      if(mode==='ssrc')data.get('audio').ssrc=7;
      if(mode==='track')data.get('video').id='another';
      if(mode==='missing')data.delete('audio');
      return data;
    };
    await h.step(1);assert.doesNotMatch(h.label.textContent,/冻结后/);
  }
});
