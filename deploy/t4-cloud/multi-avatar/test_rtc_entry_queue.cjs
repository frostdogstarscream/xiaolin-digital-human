'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {queue}=require('./rtc_entry_queue.cjs');

function trial(ms=20,pct=80){
  const timers=new Map();
  const ctx={time:0,owner:true,drops:[],timers};
  let next=0;
  const clock={
    performance:{now:()=>ctx.time},
    clearTimeout:id=>timers.delete(id),
    setTimeout(f,t){timers.set(++next,{f,due:ctx.time+t});return next;}
  };
  ctx.offer=queue(ms,pct,()=>ctx.check?ctx.check():ctx.owner,
    (i,t)=>ctx.onDelivery?ctx.onDelivery(i,t):ctx.drops.push([i,t]),clock);
  ctx.advance=end=>{
    while(true){
      const [key,job]=[...timers].sort((a,b)=>a[1].due-b[1].due)[0]||[];
      if(!job||job.due>end)break;
      timers.delete(key);ctx.time=Math.max(ctx.time,job.due);job.f();
    }
    ctx.time=end;
  };
  ctx.feed=(i,end=(i+1)*ms)=>{ctx.advance(end);return ctx.offer.push(i,(i+1)*ms);};
  ctx.fill=()=>{for(let i=0;i<12;i++)assert(ctx.feed(i));ctx.advance(255);};
  return ctx;
}

test('the same order reaches the sink with bounded release, with no sample data in the interface',()=>{
  for(const ms of [20,40,100])for(const pct of [80,100]){
    const r=trial(ms,pct);
    for(let t=0,i=0;t<=4000;t+=5){
      r.advance(t);
      if(t&&t<=3400&&t%ms===0)assert(r.offer.push(i++,t));
      if(t>=250&&(t-250)%400===0)assert(r.offer.confirm());
    }
    assert.equal(r.drops.length,3400/ms);
    for(let n=0;n<r.drops.length;n++){
      const [i,t]=r.drops[n];
      assert.equal(i,n);
      assert(t>=Math.max(250,(n+1)*ms));
      if(n)assert(t-r.drops[n-1][1]>=ms*pct/100);
    }
    assert(r.offer.state().peak<=400);
    r.offer.close();assert.equal(r.timers.size,0);
  }
});
test('no unverified release, no continuation after the age limit, and no grant after revocation',()=>{
  for(const kind of ['missing','delayed','owner','throw','revoke']){
    const r=trial();r.fill();
    if(kind==='owner')r.owner=false;
    if(kind==='throw')r.check=()=>{throw Error('lost owner');};
    if(kind==='revoke')r.offer.cancel();
    if(kind==='missing')r.advance(411);
    if(kind==='delayed')r.time=600;
    assert(!r.offer.confirm());
    r.advance(12000);assert.equal(r.drops.length,0);
    assert.equal(r.offer.state().waiting,0);assert.equal(r.timers.size,0);
  }
});
test('one delivery at most after a late timer, old scheduled callbacks stay inert on release',()=>{
  const r=trial();r.fill();r.offer.confirm();
  const old=[...r.timers.values()];
  assert.equal(r.drops.length,1);
  r.time=390;r.advance(390);assert.equal(r.drops.length,2);
  r.owner=false;r.advance(412);
  assert.equal(r.drops.length,2);
  assert.equal(r.offer.state().waiting,0);
  r.owner=true;for(const t of old)t.f();
  assert(!r.offer.confirm());assert.equal(r.drops.length,2);
  assert.equal(r.timers.size,0);
});
test('a held queue cannot become a reservoir of expired entries even with fresh statistics',()=>{
  const r=trial();r.fill();r.offer.confirm();
  r.time=490;r.advance(490);
  assert.equal(r.offer.state().reason,'aged');
  assert.equal(r.offer.state().waiting,0);
  assert.equal(r.drops.length,1);
});
test('both expiry limits hold when no callback or subsequent check is received',()=>{
  const r=trial();r.fill();r.offer.confirm();r.advance(876);
  assert.equal(r.offer.state().reason,'evidence');
  const s=trial();for(let i=0;i<=5600;i+=400){s.advance(i);assert(s.offer.confirm());}
  s.advance(6001);assert.equal(s.offer.state().reason,'time');
});
test('wrong order, duplicate clock, invalid identity, or excess backlog clears the whole queue',()=>{
  for(const pair of [[0,40],[1,20],[1,40.6],[1,NaN],[2,40],[{},40]]){
    const r=trial();assert(r.feed(0));
    assert(!r.offer.push(...pair));assert.equal(r.offer.state().waiting,0);
  }
  const s=trial(100);
  for(let n=0;n<4;n++)assert(s.feed(n,(n+1)*70));
  assert(!s.feed(4,350));assert.equal(s.offer.state().reason,'capacity');
  assert.throws(()=>trial(25,80));assert.throws(()=>trial(20,40));
});
test('throwing sink, repeated close and invalid precise clock leave no live timers',()=>{
  const r=trial();r.fill();
  r.onDelivery=()=>{throw Error('closed');};
  assert(!r.offer.confirm());assert.equal(r.offer.state().reason,'sink');
  r.offer.close();r.offer.close();assert.equal(r.timers.size,0);
  const s=trial();s.fill();s.time=200;assert(!s.offer.confirm());
});
