'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {initialReporter}=require('./rtc_transport.js');

function data(route=3,changes={}){
  const rows=[
    {type:'transport',id:'T',dtlsState:'connected',selectedCandidatePairId:'P'},
    {type:'candidate-pair',id:'P',localCandidateId:'L',remoteCandidateId:'R',transportId:'T',
     state:'succeeded',nominated:true},
    {type:'local-candidate',id:'L',candidateType:route===1?'host':'relay',protocol:'udp',
     relayProtocol:[null,undefined,'udp','tcp','tls'][route]},
    {type:'remote-candidate',id:'R',candidateType:'host',protocol:'udp'}];
  return new Map(rows.map(x=>[x.id,{...x,...changes[x.id]}]));
}

function fixture(read){
  let t=0,calls=0,next=0;
  const pending=new Map(),written=[];
  const pc={connectionState:'connected',getStats(){return read(++calls);}};
  const ws={readyState:1,bufferedAmount:0,send:x=>written.push(JSON.parse(x))};
  const owner={live:true};
  const report=initialReporter(pc,ws,'session',()=>owner.live,{
    now:()=>t,
    set:(fn,ms)=>{pending.set(++next,{fn,ms});return next;},
    clear:id=>pending.delete(id)
  });
  async function step(ms=40){
    await new Promise(resolve=>setImmediate(resolve));
    const item=[...pending.entries()].find(([,v])=>v.ms===ms);
    if(item){
      pending.delete(item[0]);
      t+=ms;
      item[1].fn();
    }
  }
  return {report,pc,ws,owner,written,pending,step,calls:()=>calls,age:n=>{t+=n;}};
}

test('connected selections require two unchanged samples and expose no endpoints',async()=>{
  for(let k=1;k<=4;k++){
    const x=fixture(()=>data(k));
    const answer=x.report();
    await x.step();
    assert.equal(await answer,true);
    assert.deepEqual(x.written,[{type:'initial_route',session:'session',route:Math.min(k,3)}]);
    assert.equal(await x.report(),false);
    assert.equal(x.calls(),2);
    assert.equal(x.pending.size,0);
  }
});
test('ambiguous, expired, unresolved and unconfirmed paths do not send',async()=>{
  const rows=[data(0),data(3,{T:{dtlsState:'connecting'}}),data(3,{P:{nominated:false}}),
              data(3,{P:{state:'in-progress'}}),data(3,{L:{id:'mismatch'}}),
              data(3,{R:{type:'local-candidate'}}),data(3,{L:{transportId:'stale'}}),
              data(3,{P:{transportId:'stale'}}),data(1,{R:{candidateType:'relay'}}),
              data(3).set('T2',{type:'transport'})];
  for(const d of rows){
    const x=fixture(()=>d);
    assert.equal(await x.report(),false);
    assert.equal(x.calls(),1);
    assert.equal(x.pending.size,0);
  }
});
test('second sample cannot switch paths or classify a new pair as the old path',async()=>{
  const changed=data(3,{T:{selectedCandidatePairId:'new'}});
  changed.set('new',{...changed.get('P'),id:'new'});
  for(const other of [data(1),data(2),data(4),changed]){
    const x=fixture(n=>n===1?data():other);
    const done=x.report();
    await x.step();
    assert.equal(await done,false);
    assert.deepEqual(x.written,[]);
  }
});
test('peer change and backpressure invalidate pending reads',async()=>{
  for(const update of [x=>x.pc.connectionState='failed',x=>x.ws.readyState=3,
                       x=>x.owner.live=false,x=>x.ws.bufferedAmount=16384,x=>x.age(500)]){
    const x=fixture(()=>data());
    const done=x.report();
    update(x);
    await x.step();
    assert.equal(await done,false);
    assert.deepEqual(x.written,[]);
  }
});
test('hung stats settle once, including when a stale promise resolves later',async()=>{
  for(const position of [1,2]){
    let resolve;
    const x=fixture(n=>n===position?new Promise(r=>resolve=r):data());
    const answer=x.report();
    if(position===2)await x.step();
    await x.step(500);
    assert.equal(await answer,false);
    resolve(data());
    await x.step();
    assert.deepEqual(x.written,[]);
    assert.equal(x.pending.size,0);
  }
});
test('stats errors and closing sockets have no effect on media',async()=>{
  for(const read of [()=>{throw Error();},()=>Promise.reject(Error()),()=>data()]){
    const x=fixture(read);x.ws.send=()=>{throw Error();};
    const result=x.report();
    await x.step();
    assert.equal(await result,false);
    assert.equal(x.pending.size,0);
  }
});
test('an intervening disconnect cancels a pending report across reconnect',async()=>{
  const x=fixture(()=>data());const answer=x.report();
  x.report.interrupt();
  await x.step();
  assert.equal(await answer,false);
  assert.equal(await x.report(),false);
  assert.deepEqual(x.written,[]);
});
