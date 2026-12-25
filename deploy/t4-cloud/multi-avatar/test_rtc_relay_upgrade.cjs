'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {exerciseRelay, install} = require('./rtc_relay_upgrade.cjs');

function harness(scenario='recover', origin='https://127.0.0.1:6445') {
  let now = 0;
  class Peer extends EventTarget {
    constructor(tier, probe) {
      super();
      this.probe = probe;
      this.calls = 0;
      this.policy = {iceTransportPolicy:tier===1?'all':'relay',iceServers:[{urls:
        tier===1?'stun:test':tier===2?'turn:test?transport=udp':'turn:test?transport=tcp'}]};
    }
    getTransceivers() {return this.probe?['audio']:['audio','video'];}
    getConfiguration() {return this.policy;}
    setConfiguration(p) {this.policy=p;}
    async setLocalDescription() {this.calls++;}
    close() {this.connectionState='closed';}
  }
  const window = {RTCPeerConnection:Peer,qwenDemo:{ready:true,listening:true,wakeState:'waiting'}};
  window.top = window;
  vm.runInNewContext('('+install.toString()+')(scenario)',
    {window,scenario,location:{origin},performance:{now:()=>++now},document:{hidden:false},DOMException});
  return window;
}

test('limit faults to the validation page and the first two offers',async () => {
  const other=harness('recover','https://127.0.0.1:6444');
  assert.equal(other.trialEvents,undefined);
  const w=harness();
  for (const tier of [1,2]) {
    const bad=new w.RTCPeerConnection(tier,false);
    await assert.rejects(bad.setLocalDescription(),{name:'OperationError'});
    assert.equal(bad.calls,0);
    bad.close();
  }
  const tcp=new w.RTCPeerConnection(3,false);
  await tcp.setLocalDescription();
  assert.equal(tcp.calls,1);
  const probe=new w.RTCPeerConnection(1,true);
  await probe.setLocalDescription();
  assert.equal(probe.getConfiguration().iceServers.length,0);
  probe.close();
  assert.equal(w.trialEvents.at(-1).idleClose,true);
  const relay=new w.RTCPeerConnection(2,true);
  await relay.setLocalDescription();
  assert.equal(relay.getConfiguration().iceServers[0].urls,'turn:test?transport=udp');
  const candidate=new Event('icecandidate');
  candidate.candidate={protocol:'udp',type:'relay',relayProtocol:'udp'};
  relay.dispatchEvent(candidate);
  relay.close();
  assert.ok(w.trialEvents.at(-1).allocatedMs < w.trialEvents.at(-1).closedMs);
  const last=new w.RTCPeerConnection(2,false);
  await last.setLocalDescription();
  assert.equal(last.calls,1);
  assert.equal(w.trialEvents.filter(e=>e.injected).length,2);
  assert.ok(!JSON.stringify(w.trialEvents).includes('turn:'));
});

test('real STUN untouched in direct and rollback fails only the retry',async () => {
  const d=harness('direct');
  const p=new d.RTCPeerConnection(1,true);
  await p.setLocalDescription();
  assert.equal(p.getConfiguration().iceServers.length,1);
  const r=harness('rollback');
  for(const tier of [1,2,3,2,3]){
    const peer=new r.RTCPeerConnection(tier,false);
    if(tier===3)await peer.setLocalDescription();
    else await assert.rejects(peer.setLocalDescription(),{name:'OperationError'});
    peer.close();
  }
  assert.equal(r.trialEvents.filter(e=>e.injected).length,3);
});

test('unexpected trial and origin refused before navigation', async () => {
  const p={addInitScript:async()=>{},goto:async()=>assert.fail('unexpected navigation')};
  await assert.rejects(exerciseRelay(p,'other'),/Unknown/);
  await exerciseRelay(p,'stay');
  await assert.rejects(p.goto('https://127.0.0.1:6444/'),/Unapproved/);
});

test('deadline injection only stalls the disposable direct peer on the validation origin',async()=>{
  const w=harness('deadline');
  for(const tier of [1,2]){
    const p=new w.RTCPeerConnection(tier,false);
    await assert.rejects(p.setLocalDescription(),{name:'OperationError'});
    p.close();
  }
  const tcp=new w.RTCPeerConnection(3,false);
  await tcp.setLocalDescription();
  assert.equal(tcp.calls,1);
  const direct=new w.RTCPeerConnection(1,true);
  let settled=false;
  void direct.setLocalDescription().then(()=>settled=true);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(settled,false);
  assert.equal(direct.calls,0);
  assert.equal(w.trialEvents.at(-1).stalled,true);
  direct.close();
  const relay=new w.RTCPeerConnection(2,true);
  await relay.setLocalDescription();
  assert.equal(relay.calls,1);
  relay.close();
  const media=new w.RTCPeerConnection(1,false);
  await media.setLocalDescription();
  assert.equal(media.calls,1);
  assert.equal(w.trialEvents.filter(x=>x.stalled).length,1);
  assert.equal(harness('deadline','https://127.0.0.1:6444').trialEvents,undefined);
});

test('hold only one waiting TCP monitor read and preserve external stats and frame callbacks',async()=>{
  let now=0,f,frame;
  const every=(call,ms)=>{assert.equal(ms,1000);f=call;};
  const video={requestVideoFrameCallback:cb=>{frame=cb;}};
  const pc={connectionState:'connected',getStats:()=>17};
  const prev=Object.getOwnPropertyDescriptor(pc,'getStats');
  const window={RTCPeerConnection:EventTarget,setInterval:every,
       qwenDemo:{pc,ready:true,listening:true,wakeState:'waiting'}};
  window.top=window;
  vm.runInNewContext('('+install.toString()+')("stats")',{
    window,document:{hidden:false,querySelector:()=>video},performance:{now:()=>now},
    location:{origin:'https://127.0.0.1:6445'}
  });
  const e={selected:'tcp',frameMs:500,probe:false};
  window.trialEvents.push(e);
  window.AvatarPerformance={watch(){window.setInterval(()=>pc.getStats(),1000);}};
  window.AvatarPerformance.watch();
  assert.equal(window.setInterval,every);
  assert.equal(f(),17);
  now=6800;
  window.qwenDemo.wakeState='checking';
  assert.equal(f(),17);
  window.qwenDemo.wakeState='waiting';
  const held=f();
  assert.equal(typeof held.then,'function');
  assert.equal(e.statsHeldMs,6800);
  assert.equal(e.heldIdle,true);
  assert.deepEqual(Object.getOwnPropertyDescriptor(pc,'getStats'),prev);
  assert.equal(pc.getStats(),17);
  assert.equal('statsNextMs' in e,false);
  now=8800;
  assert.equal(f(),17);assert.equal(e.statsNextMs,8800);
  now=16900;frame();
  assert.equal(e.afterHeldMs,16900);
  assert.equal(f(),17);assert.equal(e.statsLater,2);
});

test('only the marked data peer withholds the alternative answer while media stays up',async()=>{
  const w=harness('proof-held');
  const current=w.qwenDemo.pc={connectionState:'connected'};
  w.qwenDemo.pathProof={};
  const p=new w.RTCPeerConnection(2,true);
  p.getTransceivers=()=>[];
  let original=0;
  p.setRemoteDescription=async()=>{ original++; };
  p.getStats=async()=>new Map();
  await p.setLocalDescription();
  const e=w.trialEvents[0];
  assert.ok(e.data&&e.probe&&e.liveStart&&e.proofBound);
  void p.setRemoteDescription({sdp:'sensitive value'});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(original,0);
  assert.equal(e.held,true);
  assert.equal(current.connectionState,'connected');
  p.close();
  assert.equal(e.liveEnd,true);
  let observe;
  w.AvatarPathProof={watch(opts){observe=opts.observe;}};
  w.AvatarPathProof.watch({});
  observe({tier:1,ok:false,reason:'timeout',private:'sensitive value'});
  observe({tier:1,ok:true,reason:'confirmed'});
  assert.equal(e.accepted,false);
  assert.equal(e.reason,'timeout');
  assert.ok(!JSON.stringify(e).includes('sensitive'));
  assert.equal(e.idleClose,true);
});

test('two-way proof records direction and lifetime without transport addresses',async()=>{
  for(const selected of [true,false]){
    const w=harness('proof-direct');
    w.qwenDemo.pc={connectionState:'connected'};
    w.qwenDemo.pathProof={};
    const p=new w.RTCPeerConnection(1,true);
    p.getTransceivers=()=>[];
    p.setRemoteDescription=async()=>{};
    const stats=new Map([
      ['t',{type:'transport',dtlsState:'connected',selectedCandidatePairId:'pair'}],
      ['pair',{nominated:true,state:'succeeded',bytesSent:10,bytesReceived:selected?20:0,
               localCandidateId:'l',remoteCandidateId:'r'}],
      ['l',{candidateType:'prflx',protocol:'udp',address:'sensitive'}],
      ['r',{candidateType:'host',protocol:'udp',address:'sensitive'}],
    ]);
    p.getStats=async()=>stats;
    await p.setLocalDescription();
    await p.setRemoteDescription({});
    assert.equal(await p.getStats(),stats);
    w.qwenDemo.pc={connectionState:'connected'};
    p.close();
    const [e]=w.trialEvents;
    assert.equal(e.twoWay,selected);
    assert.equal(e.liveEnd,false);
    assert.ok(e.answerMs<=e.checkedMs && e.checkedMs<=e.closedMs);
    assert.ok(!JSON.stringify(e).includes('sensitive'));
  }
});

test('data-only instrumentation is absent on existing probes and non-loopback pages',async()=>{
  const old=harness('recover');
  const direct=new old.RTCPeerConnection(1,true);
  await direct.setLocalDescription();
  assert.equal(old.trialEvents[0].data,undefined);
  assert.equal(Object.hasOwn(old,'AvatarPathProof'),false);
  const other=harness('proof-held','https://127.0.0.1:6444');
  assert.equal(other.trialEvents,undefined);
  assert.equal(Object.hasOwn(other,'AvatarPathProof'),false);
});

test('observe the original candidate before the application closes its probe', async () => {
  for(const [tier, type, key] of [[1, 'srflx', 'reflexiveMs'], [2, 'relay', 'allocatedMs']]){
    const w = harness(tier===1 ? 'direct' : 'recover');
    const pc = new w.RTCPeerConnection(tier,true);
    const next = new w.RTCPeerConnection(tier,true);
    // Application registration happens before setLocalDescription. An observer
    // installed inside setLocalDescription loses the race to this listener.
    pc.addEventListener('icecandidate', () => pc.close(), {capture:true});
    await pc.setLocalDescription();
    await next.setLocalDescription();
    const event = new Event('icecandidate');
    event.candidate = {protocol:'udp', type, relayProtocol:'udp'};
    pc.dispatchEvent(event);
    const [first, second] = w.trialEvents;
    assert.ok(first.ms <= first[key] && first[key] < first.closedMs);
    assert.equal(second[key], undefined);
    next.close();
    next.dispatchEvent(event);
    assert.ok(second.closedMs < second[key], 'late input must still be visibly late');
    assert.ok(first[key] < first.closedMs);
  }
});
