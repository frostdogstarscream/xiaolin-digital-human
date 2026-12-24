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
