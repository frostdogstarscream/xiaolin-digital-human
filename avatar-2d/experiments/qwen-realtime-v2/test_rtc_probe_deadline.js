'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {probeUdp,probeUdpRelay,routeController}=require('./rtc_transport.js');

const ice={iceCandidatePoolSize:3,iceServers:[
  {urls:'stun:unused'}, {urls:['turn:unused?transport=udp','turn:unused?transport=tcp']}]};
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function fixture(t){
  const peers=[],timers=new Set();
  const old=global.RTCPeerConnection;
  t.after(()=>{
    if(old)global.RTCPeerConnection=old;else delete global.RTCPeerConnection;
    assert.equal(timers.size,0);
    for(const peer of peers){
      assert.equal(peer.closed,1);
      assert.equal(peer.onicecandidate,null);
    }
  });
  t.mock.method(global,'setTimeout',(fn,delay)=>{
    assert.ok(delay>0&&delay<=2500);
    timers.add(fn);return fn;
  });
  t.mock.method(global,'clearTimeout',id=>{timers.delete(id);});
  global.RTCPeerConnection=class {
    constructor(config){
      assert.equal(config.iceCandidatePoolSize,0);
      this.relay=config.iceTransportPolicy==='relay';
      this.closed=this.descriptions=0;
      peers.push(this);
    }
    addTransceiver(kind){assert.equal(kind,'audio');}
    createOffer(){
      this.late=this.onicecandidate;
      return new Promise((resolve,reject)=>{this.offer=resolve;this.fail=reject;});
    }
    setLocalDescription(){
      this.descriptions++;
      return new Promise((resolve,reject)=>{this.complete=resolve;this.abort=reject;});
    }
    success(){
      this.late({candidate:{type:this.relay?'relay':'srflx',protocol:'udp',relayProtocol:'udp'}});
    }
    close(){this.closed++;}
  };
  return {peers,expire:()=>{
    assert.equal(timers.size,1);
    [...timers][0]();
  }};
}

for(const probe of [probeUdp,probeUdpRelay]){
  test(probe.name+' cleans up at every stalled step, ignores late offers, errors and candidates',async t=>{
    const {peers,expire}=fixture(t);
    for(const step of ['offer','description','earlyCandidate','candidate']){
      const result=probe(ice),pc=peers.at(-1);
      if(step!=='offer'){pc.offer({});await tick();}
      if(step==='candidate'){pc.complete();await tick();}
      if(step==='earlyCandidate')pc.success();
      expire();
      assert.equal(await result,false);
      assert.equal(pc.closed,1);
      pc.offer({});
      pc.success();
      pc.abort?.(Error('late'));
      await tick();
      assert.equal(pc.descriptions,+(step!=='offer'));
      assert.equal(ice.iceCandidatePoolSize,3);
    }
  });

  test(probe.name+' validates candidates, signaling and a non-empty service list',async t=>{
    const {peers}=fixture(t);
    for(const step of ['candidateFirst','descriptionFirst','noCandidate','wrongProtocol',
                       'offerError','descriptionError','errorAfterCandidate']){
      const pending=probe(ice),pc=peers.at(-1);
      if(step==='offerError')pc.fail(Error('injected'));
      else{
        pc.offer({});await tick();
        if(step==='descriptionFirst'){pc.complete();await tick();}
        if(step==='wrongProtocol')pc.late({candidate:{type:pc.relay?'relay':'srflx',protocol:'tcp'}});
        else if(!['noCandidate','descriptionError'].includes(step))pc.success();
        pc.late({candidate:null});
        if(['descriptionError','errorAfterCandidate'].includes(step))pc.abort(Error('injected'));
        else pc.complete();
      }
      assert.equal(await pending,['candidateFirst','descriptionFirst'].includes(step));
    }
    assert.equal(await probe({}),false);
    assert.equal(peers.length,7);
  });
}

test('two real allocations still required after two stalled direct probes',async t=>{
  const {peers,expire}=fixture(t);
  const ctrl=routeController(),live={},upgrades=[];
  ctrl.choose(ice,1,false);ctrl.choose(ice,2,false);ctrl.attach(live,0);
  const check=now=>ctrl.check(live,now,()=>true,()=>probeUdp(ice),
                              tier=>upgrades.push(tier),()=>probeUdpRelay(ice));
  for(const now of [30000,61000]){
    const pending=check(now);
    const direct=peers.at(-1);
    direct.offer({});await tick();
    assert.equal(direct.relay,false);
    expire();await tick();
    assert.equal(direct.closed,1);
    const relay=peers.at(-1);
    assert.equal(relay.relay,true);
    await check(now+1);
    assert.equal(peers.at(-1),relay);
    relay.offer({});await tick();relay.success();relay.complete();
    await pending;
    assert.deepEqual(upgrades,now===30000?[]:[1]);
  }
  assert.equal(peers.length,4);
});

test('a stale or no longer idle peer never votes after a timeout',async t=>{
  const {peers,expire}=fixture(t);
  for(const fault of ['speech','stale']){
    const ctrl=routeController(),live={};
    ctrl.choose(ice,1,false);ctrl.choose(ice,2,false);ctrl.attach(live,0);
    let idle=true,changed=0;
    const pending=ctrl.check(live,30000,()=>idle,()=>probeUdp(ice),()=>changed++,()=>probeUdpRelay(ice));
    if(fault==='speech')idle=false;else ctrl.attach({},31000);
    expire();await pending;
    assert.equal(changed,0);
    assert.equal(peers.at(-1).relay,false);
  }
  assert.equal(peers.length,2);
});

test('cold setup consumes budget and late ICE events cannot beat a queued timeout',async t=>{
  const {peers}=fixture(t);
  let now=100;
  t.mock.method(performance,'now',()=>now);
  const Original=global.RTCPeerConnection;
  global.RTCPeerConnection=class extends Original {
    constructor(policy){super(policy);now+=2530;}
  };
  assert.equal(await probeUdp(ice),false);
  assert.equal(peers[0].offer,undefined);
  global.RTCPeerConnection=Original;
  const first=probeUdp(ice);
  now+=2501;peers.at(-1).offer({});
  assert.equal(await first,false);
  assert.equal(peers.at(-1).descriptions,0);
  const second=probeUdpRelay(ice),relay=peers.at(-1);
  relay.offer({});await tick();relay.complete();await tick();
  now+=2500;relay.success();
  assert.equal(await second,false);
});
