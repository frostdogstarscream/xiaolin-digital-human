'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {check,gather}=require('./rtc_ice_lab.cjs');
const server=k=>({urls:'turn:127.0.0.1:15167?transport='+k,username:'test',credential:'test'});
test('a local candidate sweep cannot be seeded with external servers',()=>{
  const start={action:'seed',kind:'tcp',udp:server('udp'),tcp:server('tcp')};
  check(start);check({...start,kind:'udp'});
  for(const kind of ['direct','auto',null])assert.throws(()=>check({...start,kind}));
  assert.throws(()=>check({...start,tcp:{...start.tcp,urls:'turn:192.0.2.1:15167?transport=tcp'}}));
});
test('an empty gather retains only reduced evidence and removes the listeners',async()=>{
  const pc=new EventTarget();
  pc.iceGatheringState='complete';pc.localDescription={sdp:'v=0\r\nprivate-value'};
  global.window={pc,controller:{tier:2},playLeg:async()=>{
    await Promise.resolve();
    pc.dispatchEvent(Object.assign(new Event('icecandidateerror'),{errorCode:701,url:'private-value'}));
    throw Error('音视频候选收集超时');
  }};
  try{
    const out=await gather({attempt:2});
    assert.equal(out.trace.reason,'empty');assert.equal(out.trace.success,false);
    assert.equal(out.trace.errors[0][1],701);
    pc.dispatchEvent(new Event('icecandidateerror'));
    assert.equal(out.trace.errors.length,1);
    assert(!JSON.stringify(out).includes('private-value'));
  }finally{delete global.window;}
});
test('coarse diagnostics separate policy and quota without retaining error text',async()=>{
  const pc=new EventTarget();
  pc.iceGatheringState='complete';pc.localDescription={sdp:'v=0'};
  const messages=['connection failed','blocked','authentication failed','quota','timeout',
                  'unfamiliar private-value','DNS error'];
  global.window={pc,controller:{tier:2},playLeg:async()=>{
    await Promise.resolve();
    for(const message of messages){
      pc.dispatchEvent(Object.assign(new Event('icecandidateerror'),{errorCode:701,errorText:message}));
    }
    throw Error('音视频候选收集超时');
  }};
  try{
    const out=await gather({attempt:2,classify:true});
    assert.deepEqual(out.trace.categories,['connect','policy','auth','quota','timeout','other','resolution']);
    assert(!JSON.stringify(out).includes('private-value'));
  }finally{delete global.window;}
});
