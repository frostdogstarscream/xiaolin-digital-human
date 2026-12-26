'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {watch,protectStats}=require('./performance_monitor.js');

function deferred(){
  let resolve,reject;
  const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});
  return {promise,resolve,reject};
}
function setup(t,{protect=true}={}){
  let tick,change,seq=0,id=0,checks=0,reconnects=0,now=0;
  const timers=new Map(),rows=[];
  t.mock.method(global,'setInterval',fn=>{tick=fn;return 123;});
  t.mock.method(global,'setTimeout',(fn,ms)=>{assert.equal(ms,1500);timers.set(++id,fn);return id;});
  t.mock.method(global,'clearTimeout',id=>timers.delete(id));
  t.mock.method(performance,'now',()=>now);
  global.document={hidden:false,addEventListener:(_,fn)=>change=fn,removeEventListener:()=>{}};
  t.after(()=>{delete global.document;});
  function stat(n){
    return new Map([['v',{type:'inbound-rtp',kind:'video',id:'v',ssrc:15,
             timestamp:n*1000,framesDecoded:n*50,framesReceived:n*50,packetsReceived:n*120}]]);
  }
  const demo={ws:{readyState:1,bufferedAmount:0,send:s=>rows.push(JSON.parse(s).metrics)},
              checkRoute:()=>{checks++;}};
  function attach(enabled=true){
    const peer=demo.pc={connectionState:'connected',calls:0,queue:[],getStats(){
      this.calls++;
      return this.queue.length?this.queue.shift()():stat(++seq);
    }};
    if(enabled)protectStats(peer);
    return peer;
  }
  const pc=attach(protect);
  const stop=watch(demo,{},{},()=>reconnects++);
  return {demo,timers,rows,stat,pc,tick,stop,attach,change,
    expire(){assert.equal(timers.size,1);[...timers.values()][0]();},
    advance(ms){now+=ms;},checks:()=>checks,reconnects:()=>reconnects};
}

test('one missing poll cannot silence frame feedback and idle route checks forever',async t=>{
  const p=setup(t),stale=deferred();
  await p.tick();await p.tick();
  p.pc.queue.push(()=>stale.promise);
  const call=p.tick();await p.tick();
  assert.equal(p.pc.calls,3);
  p.expire();await call;
  await p.tick();
  assert.equal(p.rows.length,1);
  await p.tick();
  stale.resolve(p.stat(1200));await p.tick();
  assert.deepEqual(p.rows.map(x=>x.stats_timeouts),[0,1,1]);
  assert.deepEqual(p.rows.map(x=>x.framesDecoded),[50,50,50]);
  assert.equal(p.timers.size,0);
  assert.equal(p.checks(),3);
  assert.equal(p.reconnects(),0);
  p.stop();
});

test('late failures and superseded ticks cannot release a newer peer lock',async t=>{
  const p=setup(t),old=deferred(),fresh=deferred();
  p.pc.queue.push(()=>old.promise);
  const before=p.tick(),pc=p.attach();
  pc.queue.push(()=>fresh.promise);
  const after=p.tick();
  await before;
  old.reject(Error('closed peer'));
  await p.tick();await p.tick();
  assert.equal(pc.calls,1);
  fresh.resolve(p.stat(0));await after;await p.tick();
  assert.deepEqual(p.rows.map(x=>x.stats_timeouts),[0]);
  assert.equal(p.timers.size,0);
  p.stop();
});

test('two unreturned promises bound concurrent reads but leave standby checks usable',async t=>{
  const p=setup(t),hung=deferred();
  p.pc.queue.push(()=>hung.promise,()=>new Promise(()=>{}));
  for(let i=0;i<2;i++){
    const call=p.tick();p.expire();await call;
  }
  for(let i=0;i<32;i++)await p.tick();
  assert.equal(p.reconnects(),0);
  assert.equal(p.rows.length,0);
  assert.equal(p.pc.calls,2);
  assert.equal(p.checks(),33);
  hung.resolve(p.stat(1000));await Promise.resolve();
  await p.tick();await p.tick();
  assert.equal(p.rows[0].stats_timeouts,2);
  assert.equal(p.rows[0].stats_skips,32);
  assert.equal(p.rows[0].framesDecoded,50);
  p.stop();
});

test('timers cleared at suspend and shutdown; late results do not restart the page',async t=>{
  const p=setup(t),a=deferred(),b=deferred();
  p.pc.queue.push(()=>a.promise,()=>b.promise);
  const first=p.tick();
  document.hidden=true;p.change();await first;
  assert.equal(p.timers.size,0);
  document.hidden=false;p.change();
  const again=p.tick();p.stop();await again;
  assert.equal(p.timers.size,0);
  a.resolve(p.stat(1));b.resolve(p.stat(2));
  await Promise.resolve();
  assert.equal(p.rows.length+p.checks(),0);
});

test('fresh baseline after a synchronous throw, a rejection and delayed timer delivery',async t=>{
  const p=setup(t);
  p.pc.queue.push(()=>{throw Error('closed');},()=>Promise.reject(Error('stopped')),
                  ()=>{p.advance(1510);return p.stat(1);});
  for(let n=0;n<5;n++)await p.tick();
  assert.equal(p.rows.length,1);
  assert.equal(p.rows[0].stats_timeouts,1);
  assert.equal(p.rows[0].stats_skips,0);
  assert.equal(p.timers.size,0);
  p.stop();
});

test('off remains uninstrumented; opting in a later peer bypasses an old blocked read',async t=>{
  const p=setup(t,{protect:false});
  await p.tick();await p.tick();
  assert.equal('stats_timeouts' in p.rows[0],false);
  const stuck=deferred();
  p.pc.queue.push(()=>stuck.promise);
  const before=p.tick();
  assert.equal(p.timers.size,0);
  for(let i=0;i<15;i++)await p.tick();
  assert.equal(p.pc.calls,3);
  const pc=p.attach();
  await p.tick();
  stuck.reject(Error('old'));await before;await p.tick();
  assert.equal(pc.calls,2);
  assert.deepEqual(p.rows.map(x=>x.stats_timeouts),[undefined,0]);
  p.stop();
});

test('an unguarded stalled peer cannot block a different unguarded connection',async t=>{
  const p=setup(t,{protect:false}),old=deferred();
  p.pc.queue.push(()=>old.promise);
  const first=p.tick(),fresh=p.attach(false);
  await p.tick();await p.tick();
  assert.equal(fresh.calls,2);
  assert.equal(p.checks(),1);
  assert.deepEqual(p.rows.map(x=>x.framesDecoded),[50]);
  assert.equal(p.timers.size,0);
  old.resolve(p.stat(1000));await first;await p.tick();
  assert.deepEqual(p.rows.map(x=>x.framesDecoded),[50,50]);
  assert.equal(p.reconnects(),0);
  p.stop();
});

test('an old unguarded rejection cannot unlock a read on the new peer',async t=>{
  const p=setup(t,{protect:false}),old=deferred(),next=deferred();
  p.pc.queue.push(()=>old.promise);
  const first=p.tick(),fresh=p.attach(false);
  fresh.queue.push(()=>next.promise);
  const second=p.tick();
  assert.equal(fresh.calls,1);
  old.reject(Error('stale'));await first;
  for(let i=0;i<12;i++)await p.tick();
  assert.equal(fresh.calls,1);
  next.resolve(p.stat(0));await second;await p.tick();
  assert.deepEqual(p.rows.map(x=>x.framesDecoded),[50]);
  p.stop();
});

test('suspending a peer does not multiply unguarded requests on that same peer',async t=>{
  const p=setup(t,{protect:false}),read=deferred();
  p.pc.queue.push(()=>read.promise);
  const first=p.tick();
  for(let i=0;i<10;i++){
    document.hidden=true;p.change();
    document.hidden=false;p.change();await p.tick();
  }
  assert.equal(p.pc.calls,1);
  read.resolve(p.stat(4000));await first;
  await p.tick();await p.tick();
  assert.deepEqual(p.rows.map(x=>x.framesDecoded),[50]);
  p.stop();
});

test('a stalled unguarded poll cannot own the next role or multiply on rapid switches',async t=>{
  const p=setup(t,{protect:false}),a=deferred(),b=deferred();
  p.demo.avatarId='amber';p.pc.queue.push(()=>a.promise,()=>b.promise);
  const before=p.tick();
  p.demo.avatarId='blue';
  const after=p.tick();
  assert.equal(p.pc.calls,2);
  for(let i=0;i<12;i++){p.demo.avatarId='change'+i;await p.tick();}
  assert.equal(p.pc.calls,2);
  a.resolve(p.stat(5));await before;
  await p.tick();
  assert.equal(p.pc.calls,3);
  await p.tick();
  assert.equal(p.rows.length,1);
  b.reject(Error('late'));await after;await p.tick();
  assert.deepEqual(p.rows.map(x=>x.framesDecoded),[50,50]);
  assert.equal(p.timers.size,0);
  p.stop();
});

for(const protect of [false,true]){
  test('a role change invalidates a successful poll even between ticks, timeout protection '+protect,async t=>{
    const p=setup(t,{protect});
    await p.tick();await p.tick();
    p.demo.avatarId='blue';
    await p.tick();
    assert.equal(p.rows.length,1);
    assert.equal(p.checks(),1);
    await p.tick();
    assert.deepEqual(p.rows.map(x=>x.framesDecoded),[50,50]);
    assert.equal(p.checks(),2);
    p.stop();
  });
}

test('a control socket replacement invalidates the active sample and previous baseline',async t=>{
  const p=setup(t),read=deferred();
  await p.tick();
  p.pc.queue.push(()=>read.promise);
  const first=p.tick(),received=[];
  p.demo.ws={readyState:1,bufferedAmount:0,send:s=>received.push(JSON.parse(s).metrics)};
  read.resolve(p.stat(2));await first;
  assert.equal(received.length,0);
  await p.tick();
  assert.equal(received.length,0);
  await p.tick();
  assert.deepEqual(received.map(x=>x.framesDecoded),[50]);
  p.stop();
});

test('a synchronous route check replacing the owner cannot publish to the next channel',async t=>{
  const p=setup(t),rows=[];
  p.demo.checkRoute=()=>{
    p.demo.ws={readyState:1,bufferedAmount:0,send:s=>rows.push(JSON.parse(s).metrics)};
    p.attach();
  };
  await p.tick();await p.tick();
  assert.equal(rows.length+p.rows.length,0);
  p.demo.checkRoute=()=>{};
  await p.tick();await p.tick();
  assert.equal(rows.length,1);
  p.stop();
});
