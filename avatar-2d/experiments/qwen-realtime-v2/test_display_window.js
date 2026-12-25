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
