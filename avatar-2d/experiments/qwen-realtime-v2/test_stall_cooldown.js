'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {watch,protectStall}=require('./performance_monitor.js');

function monitor(t,owner){
  let tick,change,now=0,frames=500,n=0,played=0;
  const retries=[],rows=[];
  t.mock.method(global,'setInterval',fn=>{tick=fn;return 57;});
  t.mock.method(performance,'now',()=>now);
  global.document={hidden:false,addEventListener:(_,fn)=>change=fn,removeEventListener:()=>{}};
  global.MediaStream=class {
    constructor(tracks){this.tracks=tracks;}
    getTracks(){return this.tracks;}
  };
  const video={srcObject:new MediaStream([]),play:async()=>{played++;}};
  const demo={avatarId:'amber',checkRoute:()=>{}};
  function stats(){
    return new Map([['v',{type:'inbound-rtp',kind:'video',id:'v',ssrc:5,
      timestamp:++n*1000,framesDecoded:frames,framesReceived:50*n,packetsReceived:180*n}]]);
  }
  function bind(guard=true){
    const pc=demo.pc={connectionState:'connected',getStats:stats};
    demo.ws={readyState:1,bufferedAmount:0,send:s=>rows.push(JSON.parse(s).metrics)};
    if(guard)protectStall(pc);
    return pc;
  }
  const stop=watch(demo,video,{},()=>retries.push(now),owner);
  t.after(()=>{stop();delete global.document;delete global.MediaStream;});
  return {demo,rows,bind,retries,stats,change,played:()=>played,
    async step(count=1,healthy=false){
      for(let i=0;i<count;i++){
        now+=1000;
        if(healthy)frames+=50;
        await tick();
      }
    }};
}

test('guarded replacement peer can rebind its own tracks but waits until 60s for another stall reconnect',async t=>{
  const m=monitor(t);
  m.bind();await m.step(6);
  assert.deepEqual(m.retries,[6000]);
  m.bind();await m.step(6);
  assert.equal(m.played(),2);
  assert.deepEqual(m.retries,[6000]);
  await m.step(53);
  assert.deepEqual(m.retries,[6000]);
  await m.step();
  assert.deepEqual(m.retries,[6000,66000]);
  assert.equal(m.rows.filter(r=>r.reconnect_idle).length,2);
});

test('visibility and control changes discard stall age but not retry spacing',async t=>{
  const m=monitor(t);
  m.bind();await m.step(6);
  document.hidden=true;m.change();await m.step();
  document.hidden=false;m.change();await m.step(3);
  assert.equal(m.played(),1);
  m.demo.ws={...m.demo.ws};
  await m.step(6);
  assert.equal(m.played(),2);
  assert.deepEqual(m.retries,[6000]);
});

test('current role owns the delay and an active turn blocks recovery even after expiry',async t=>{
  const m=monitor(t);
  m.bind();await m.step(6);
  m.demo.avatarId='teal';
  m.bind();await m.step(6);
  assert.deepEqual(m.retries,[6000,12000]);
  m.demo.speaking=true;m.bind();await m.step(65);
  assert.deepEqual(m.retries,[6000,12000]);
  assert.equal(m.played(),2);
  m.demo.speaking=false;await m.step(3);
  assert.deepEqual(m.retries,[6000,12000,80000]);
});

test('independent unprotected connections retain the original timing',async t=>{
  const m=monitor(t);
  m.bind(false);await m.step(6);m.bind(false);await m.step(6);
  assert.deepEqual(m.retries,[6000,12000]);
});

test('an old read does not reconnect or send quality data after a role change on the same peer',async t=>{
  const m=monitor(t);
  const pc=m.bind();
  await m.step(5);
  let done;
  pc.getStats=()=>new Promise(resolve=>done=resolve);
  const last=m.step();
  m.demo.avatarId='teal';
  done(m.stats());await last;
  assert.equal(m.rows.length,4);
  assert.deepEqual(m.retries,[]);
  pc.getStats=m.stats;await m.step(5);
  assert.deepEqual(m.retries,[]);
  await m.step();
  assert.deepEqual(m.retries,[12000]);
});

for(const mode of ['role','session','generation']){
  test('ordinary peer cannot apply stale stalls across a '+mode+' change',async t=>{
    let generation=0;
    const m=monitor(t,()=>{const n=generation;return ()=>n===generation;});
    const pc=m.bind(false);
    await m.step(5);
    let done;
    pc.getStats=()=>new Promise(resolve=>done=resolve);
    const pending=m.step();
    if(mode==='role')m.demo.avatarId='teal';
    if(mode==='session')m.demo.session='second';
    if(mode==='generation')generation++;
    done(m.stats());await pending;
    assert.equal(m.rows.length,4);
    assert.deepEqual(m.retries,[]);
    pc.getStats=m.stats;await m.step(5);
    assert.deepEqual(m.retries,[]);
    await m.step();
    assert.deepEqual(m.retries,[12000]);
    assert.ok(m.rows.every(row=>!('session' in row||'avatarId' in row||'generation' in row)));
  });
}

test('recovery during the cooldown is not a pending reconnect',async t=>{
  const m=monitor(t);
  m.bind();await m.step(6);
  m.bind();await m.step(10);
  await m.step(60,true);
  assert.deepEqual(m.retries,[6000]);
  assert.ok(!m.rows.at(-1).stall_ms);
});
