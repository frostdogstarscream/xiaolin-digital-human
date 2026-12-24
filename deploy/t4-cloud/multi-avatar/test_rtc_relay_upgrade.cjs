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
