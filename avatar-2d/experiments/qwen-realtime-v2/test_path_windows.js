'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const monitor=require('./performance_monitor.js');
const transport=require('./rtc_transport.js');

function report(n,change={},stalled=false){
  const id=change.id??'ice-selection-A';
  const stats=new Map([
    ['transport',{type:'transport',id:change.tx??'transport',selectedCandidatePairId:id,
      selectedCandidatePairChanges:change.serial??1}],
    [id,{type:'candidate-pair',id,localCandidateId:'local',remoteCandidateId:change.remote??'server',
      currentRoundTripTime:.2}],
    ['local',{candidateType:'relay',relayProtocol:change.protocol??'udp'}]]);
  for(const kind of ['audio','video']){
    stats.set(kind,{type:'inbound-rtp',kind,id:kind,ssrc:100,timestamp:n*1000,packetsReceived:90*n,
      bytesReceived:52000*n,packetsLost:0,framesDecoded:stalled?0:50*n,framesReceived:n*50,
      freezeCount:0,totalFreezesDuration:0});
  }
  return stats;
}

test('two polls cannot bridge a change of ICE selection even on one relay protocol',()=>{
  for(const patch of [{id:'ice-selection-B'},{tx:'another'},{remote:'newserver'},
                      {serial:3},{protocol:'tcp'}]){
    const a=monitor.snapshot(report(1),50),b=monitor.snapshot(report(2,patch),100);
    assert.equal(monitor.measure(a,b),null);
    const next=monitor.measure(b,monitor.snapshot(report(3,patch),150));
    assert.equal(next.decoded_fps,50);
    assert.doesNotMatch(JSON.stringify(next),/ice-selection|newserver|transport/);
  }
});

test('ambiguous transports and loss of selected path start fresh baselines',()=>{
  const a=monitor.snapshot(report(1),50);
  for(const mode of ['two','absent','dangling']){
    const s=report(2);
    if(mode==='two')s.set('other',{...s.get('transport'),id:'other'});
    if(mode==='absent')s.delete('transport');
    if(mode==='dangling')s.delete('ice-selection-A');
    const b=monitor.snapshot(s,100);
    assert.equal(monitor.measure(a,b),null);
    assert.equal(monitor.measure(b,monitor.snapshot(report(3),150)),null);
  }
});

test('one quiet or congested sample after a break cannot finish the old streak',()=>{
  for(const mode of ['','align']){
    const pc={},pair=['audio','video'].map(kind=>({track:{kind},jitterBufferTarget:null}));
    for(const r of pair)transport.bindReceiver(pc,r,60,true,mode);
    const apply=(bad=true)=>{
      const row={window_ms:1000,framesDecoded:50,route_id:3,rtt_ms:bad?190:40,
        audio_buffer_ms:390,video_buffer_ms:185};
      transport.observeBuffer(pc,row,true,true);
      return row.playout_target_ms;
    };
    assert.equal(apply(),60);
    transport.observeBuffer(pc,null,false);
    assert.equal(apply(),60);
    assert.equal(apply(),mode?240:120);
    if(mode)continue;
    for(let i=0;i<5;i++)assert.equal(apply(false),120);
    transport.observeBuffer(pc,null,false);
    assert.equal(apply(false),120);
    for(let i=0;i<5;i++)apply(false);
    assert.equal(pair[0].jitterBufferTarget,60);
  }
});

function setup(t){
  let tick,n=0,rebind=0,reconnect=0,cb;
  const sent=[],label={},changes={},samples=[];
  const video={srcObject:{getTracks:()=>[]},play:async()=>rebind++,
    requestVideoFrameCallback(f){cb=f;return n;},cancelVideoFrameCallback(){cb=null;}};
  t.mock.method(global,'setInterval',fn=>{tick=fn;return 0;});
  global.document={hidden:false,addEventListener(){},removeEventListener(){}};
  global.MediaStream=class{getTracks(){return [];}};
  const pc={connectionState:'connected',async getStats(){
    n++;
    if(changes.failure)throw Error('stopped');
    const stats=report(n,changes,changes.stalled);
    samples.push(stats);
    return stats;
  }};
  const ws={readyState:1,bufferedAmount:0,send(data){sent.push(JSON.parse(data).metrics);}};
  const demo={pc,ws,checkRoute(){},avatarId:'fiction1',session:'test'};
  const targets=['video','audio'].map(kind=>({track:{kind},jitterBufferTarget:null}));
  for(const r of targets)transport.bindReceiver(pc,r,60,true);
  monitor.tracePlayout(pc,true);
  const stop=monitor.watch(demo,video,label,()=>reconnect++);
  t.after(()=>{stop();delete global.document;delete global.MediaStream;});
  return {sent,changes,demo,label,targets,samples,get rebind(){return rebind;},
    get reconnect(){return reconnect;},step:async(count=1)=>{
      for(let i=0;i<count;i++){
        const frame=changes.frame;
        if(frame!==undefined)cb?.(0,{presentedFrames:frame,presentationTime:frame*20,receiveTime:frame*20-10});
        await tick();
      }
    }};
}

test('a same-tier handoff cannot rebind or reconnect on old decoded stalls',async t=>{
  const h=setup(t);
  h.changes.stalled=true;
  await h.step(3);
  assert.equal(h.sent.at(-1).stall_ms,2000);
  h.changes.id='ice-selection-B';
  await h.step();
  assert.equal(h.rebind,0);
  assert.equal(h.label.textContent,'');
  assert.equal(h.sent.length,2);
  await h.step();
  assert.equal(h.sent.at(-1).stall_ms,1000);
  assert.equal(h.sent.at(-1).freeze_first,h.sent.at(-1).playout_sequence);
  await h.step(2);
  assert.equal(h.rebind,1);
  await h.step(2);
  assert.equal(h.reconnect,1);
  assert.equal(h.samples.length,9);
});

for(const mode of ['failed','role','socket','paused','switch']){
  test('delay target requires consecutive valid windows after '+mode, async t=>{
    const h=setup(t);
    await h.step(2);
    if(mode==='role')h.demo.avatarId='fiction2';
    if(mode==='socket')h.demo.ws={...h.demo.ws};
    if(mode==='switch')h.changes.serial=3;
    if(mode==='failed')h.changes.failure=true;
    if(mode==='paused')document.hidden=true;
    await h.step();
    h.changes.failure=false;document.hidden=false;
    if(mode==='paused'||mode==='failed')await h.step();
    await h.step();
    assert.deepEqual(h.targets.map(r=>r.jitterBufferTarget),[60,60]);
    await h.step();
    assert.deepEqual(h.targets.map(r=>r.jitterBufferTarget),[120,120]);
    assert.doesNotMatch(JSON.stringify(h.sent),/ice-selection|fiction|transport/);
  });
}

test('a frame delivered after an exception never carries the old receive interval',async t=>{
  const h=setup(t);
  await h.step();
  h.changes.frame=5;await h.step();
  h.changes.failure=true;h.changes.frame=8;await h.step();
  h.changes.failure=false;h.changes.frame=undefined;await h.step();
  h.changes.frame=38;await h.step();
  assert.equal(h.sent.at(-1).receive_gap_ms,0);
  assert.equal(h.sent.at(-1).present_gap_ms,0);
});
