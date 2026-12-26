'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const monitor=require('./performance_monitor.js');

function snap(id='v',ssrc=11,route=1){
  return {video:{id,ssrc},route_id:route};
}

test('callbacks and submissions use the same page interval, not inbound timestamps',()=>{
  const m=monitor.displayWindow();
  m.observe(50);
  assert.equal(m.read(snap(),1000,true),null);
  for(let i=51;i<=100;i++)if(i!==65&&i!==79)m.observe(i);
  const out=m.read(snap(),2000,true);
  assert.deepEqual(out,{ms:1000,submitted:50,callbacks:48});
  assert.equal(monitor.displayLabel(out),'提交 50.0 fps · 回调 48.0 fps');
  m.observe(101);
  assert.equal(monitor.displayLabel(m.read(snap(),2250,true)),'提交 4.0 fps · 回调 4.0 fps');
});

test('an unobserved baseline is distinct from a real zero in an observed window',()=>{
  const m=monitor.displayWindow();
  assert.equal(m.read(snap(),0,true),null);
  assert.equal(m.read(snap(),1000,true),null);
  assert.equal(monitor.displayLabel(null),'提交 — fps · 回调 — fps');
  m.observe(3);
  assert.equal(m.read(snap(),2000,true),null);
  assert.deepEqual(m.read(snap(),3000,true),{ms:1000,submitted:0,callbacks:0});
  m.reset();
  assert.equal(m.read(snap(),4000,true),null);
});

test('hide counter resets, jumps, malformed metadata and excessively delayed reads',()=>{
  for(const [at,n] of [[999,2],[1200,2],[5001,4],[NaN,3],[2000,0],[2000,1],
                       [2000,NaN],[2000,null],[2000,999],[2000,2.2]]){
    const m=monitor.displayWindow();
    m.observe(1);m.read(snap(),1000,true);
    m.observe(n);
    assert.equal(m.read(snap(),at,true),null);
  }
  const m=monitor.displayWindow();
  m.observe(41);m.read(snap(),1000,true);
  [42,2,43].forEach(m.observe);
  assert.equal(m.read(snap(),2000,true),null);
  m.observe(44);
  assert.deepEqual(m.read(snap(),3000,true),{ms:1000,submitted:1,callbacks:1});
});

test('do not combine media elements, SSRCs, route changes or paused intervals',()=>{
  const origin={},replacement={};
  for(const [s,playing,src] of [[snap('new'),true,origin],[snap('v',12),true,origin],
      [snap('v',11,2),true,origin],[snap(),false,origin],[snap(),true,replacement],
      [snap('',11),true,origin],[snap('v',-1),true,origin],[null,true,origin]]){
    const m=monitor.displayWindow();
    m.observe(1);m.read(snap(),1000,true,origin);
    m.observe(2);assert.equal(m.read(s,2000,playing,src),null);
  }
});

test('watch displays independent rates without extra polls, callbacks or changes to feedback',async t=>{
  let tick,cb,now=0,reads=0,scheduled=0,hl;
  t.mock.method(global,'setInterval',fn=>{tick=fn;return 0;});
  t.mock.method(performance,'now',()=>now);
  global.document={hidden:false,addEventListener:(k,f)=>hl=f,removeEventListener:()=>{}};
  const rows=[],label={},video={
    requestVideoFrameCallback(f){cb=f;return ++scheduled;},cancelVideoFrameCallback(){}
  };
  const demo={pc:{connectionState:'connected',getStats(){
    const index=++reads;
    return new Map([['video',{type:'inbound-rtp',kind:'video',ssrc:1,id:'v',
      timestamp:index*1000,bytesReceived:index*1024,framesDecoded:index*50}]]);
  }},ws:{readyState:1,bufferedAmount:0,send:s=>rows.push(JSON.parse(s).metrics)}};
  const stop=monitor.watch(demo,video,label);
  t.after(()=>{stop();delete global.document;});
  const send=n=>cb(0,{presentedFrames:n,presentationTime:n*20});
  await tick();
  send(1);now=1000;await tick();
  assert.match(label.textContent,/提交 — fps · 回调 — fps/);
  for(let n=2;n<=46;n++)if(n!==5)send(n);
  now=1900;await tick();
  assert.match(label.textContent,/解码 50 fps · 提交 50.0 fps · 回调 48.9 fps/);
  assert.equal(rows[1].presented_fps,45);
  assert.equal(rows[1].callback_skips,1);
  assert.equal(rows[1].callbacks,undefined);
  assert.equal(rows[1].submitted,undefined);
  assert.equal(rows.length,2);
  assert.equal(reads,3);
  assert.equal(scheduled,46);
  const stale=cb;
  hl();assert.equal(label.textContent,'');now+=1000;await tick();
  stale(0,{presentedFrames:888});
  now+=1000;await tick();
  assert.match(label.textContent,/提交 — fps · 回调 — fps/);
});

test('replay preserves zero windows and excludes both the initial anchor and the partial tail',()=>{
  const {replay}=require('./replay_display_window.cjs');
  const point=(n,t)=>[n,0,0,0,t];
  const rows=[point(1,5),point(3,1000005),point(4,2200000)];
  assert.deepEqual(replay(rows),{windows:2,submitted:2,callbacks:1,empty:1,multiple:1,remaining_callbacks:1});
  for(const bad of [[],[point(1,5),point(1,10)],[point(2,5),point(3,4)],
                    [point(1,0),point(1000,1000000)],[point('7',2)],[point(1,0),point(2,600000001)]]){
    assert.throws(()=>replay(bad));
  }
});

async function readout(t) {
  let tick,cb,reads=0,callbacks=0,mode='unknown';
  t.mock.method(global,'setInterval',fn=>{tick=fn;return 0;});
  global.document={hidden:false,addEventListener(){},removeEventListener(){}};
  const label={},rows=[],video={
    requestVideoFrameCallback(f){cb=f;return ++callbacks;},cancelVideoFrameCallback(){}
  };
  const pc={connectionState:'connected',getStats(){
    const i=++reads;
    const video={type:'inbound-rtp',kind:'video',id:'v',ssrc:1,
      timestamp:i*1000,framesDecoded:i*50,bytesReceived:60000*i};
    const audio={type:'inbound-rtp',kind:'audio',id:'a',ssrc:2,
      timestamp:i*1000,bytesReceived:8000*i,codecId:'opus'};
    if(mode!=='unknown') {
      Object.assign(video,{totalFreezesDuration:mode==='frozen'?0.15:0,packetsLost:0});
      Object.assign(audio,{packetsLost:0,concealedSamples:mode==='lost'?2880:0});
    }
    if(mode==='nulls'){
      video.totalFreezesDuration=video.bytesReceived=audio.packetsLost=audio.concealedSamples=null;
    }
    if(mode==='unit')audio.concealedSamples=1;
    if(mode.startsWith('narrow')){
      audio.codecId='narrow';
      if(mode==='narrowlost')audio.concealedSamples=960;
    }
    return new Map([['v',video],['a',audio],['opus',{type:'codec',clockRate:mode==='noclock'?null:48000}],
      ['narrow',{type:'codec',clockRate:16000}],
      ['t',{type:'transport',selectedCandidatePairId:'p'}],
      ['p',{localCandidateId:'l'}],['l',{candidateType:'relay',relayProtocol:'tcp'}]]);
  }};
  const demo={pc,checkRoute(){},ws:{readyState:1,bufferedAmount:0,send:s=>rows.push(JSON.parse(s).metrics)}};
  const stop=monitor.watch(demo,video,label);
  t.after(()=>{stop();delete global.document;});
  let n=0;
  return async(kind,rx=[])=>{
    mode=kind;
    for(const receiveTime of rx)cb(0,{presentedFrames:++n,presentationTime:n*20,receiveTime});
    const count=reads;
    await tick();
    assert.equal(reads,count+1);
    assert.equal(callbacks,n+1);
    return {text:label.textContent,feedback:rows.at(-1)};
  };
}

test('no counter or no receive timestamps must not be displayed as a perfect window',async t=>{
  const tick=await readout(t);
  await tick('unknown');
  const {text,feedback}=await tick('unknown',[undefined,undefined]);
  assert.match(text,/视频冻结 — ms/);
  assert.match(text,/接收间隔 — ms/);
  assert.match(text,/音频丢包 —/);
  assert.match(text,/实收视频 480 kbps/);
  assert.equal(feedback.freeze_ms,undefined);
  assert.equal(feedback.receive_gap_ms,0);
  assert.equal(feedback.audio_lost,undefined);
});

test('real zero, missing arrivals, video freezes and audio concealment remain distinct',async t=>{
  const tick=await readout(t);
  await tick('normal');
  const zero=await tick('normal',[12,12]);
  assert.match(zero.text,/接收间隔 0 ms/);
  assert.match(zero.text,/视频冻结 0 ms/);
  assert.match(zero.text,/音频丢包 0/);
  assert.match(zero.text,/音频补偿 0 ms/);
  const a=await tick('lost',[32,53]);
  assert.match(a.text,/视频冻结 0 ms/);
  assert.match(a.text,/音频补偿 60 ms/);
  assert.match(a.text,/接收间隔 21 ms/);
  assert.equal(a.feedback.freeze_ms,0);
  assert.equal(a.feedback.audio_concealed,undefined);
  assert.equal(a.feedback.audio_clock_hz,undefined);
  const b=await tick('frozen');
  assert.match(b.text,/视频冻结 150 ms/);
  assert.match(b.text,/接收间隔 — ms/);
  assert.match(b.text,/音频补偿 — ms/);
  assert.equal(b.feedback.freeze_ms,150);
});

test('only comparable arrival timestamps count even when another callback has null metadata',async t=>{
  const tick=await readout(t);
  await tick('normal');
  const {text,feedback}=await tick('normal',[null,1210,1230]);
  assert.match(text,/接收间隔 20 ms/);
  assert.equal(feedback.receive_gap_ms,20);
});

test('different audio clocks, missing stats and counter resets cannot claim zero concealment',async t=>{
  const tick=await readout(t);
  await tick('normal');
  assert.match((await tick('unit')).text,/音频补偿 <1 ms/);
  assert.match((await tick('normal')).text,/音频补偿 — ms/);
  assert.match((await tick('noclock')).text,/音频补偿 — ms/);
  assert.match((await tick('narrow')).text,/音频补偿 — ms/);
  assert.match((await tick('narrowlost')).text,/音频补偿 60 ms/);
  const {text}=await tick('nulls');
  assert.match(text,/视频冻结 — ms/);
  assert.match(text,/音频丢包 —/);
  assert.match(text,/实收视频 — kbps/);
  assert.match(text,/音频补偿 — ms/);
});
