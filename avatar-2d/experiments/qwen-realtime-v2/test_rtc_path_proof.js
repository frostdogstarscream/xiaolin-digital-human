'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const proof=require('./rtc_path_proof.js');
const api=require('./rtc_transport.js');

const udp='turn:127.0.0.1:30010?transport=udp',tcp='turn:127.0.0.1:30011?transport=tcp';
const config={iceServers:[{urls:['stun:127.0.0.1:30012',udp,tcp]}]};
const direct=api.routeController().choose(config,0,false,'direct');
const relay=api.routeController().choose(config,0,false,'udp');
const description=['m=application 9 UDP/DTLS/SCTP webrtc-datachannel','a=mid:0','a=ice-ufrag:abcd',
  'a=ice-pwd:'+'x'.repeat(24),'a=fingerprint:sha-256 '+'AB:'.repeat(31)+'AB',
  'a=candidate:1 1 udp 123 127.0.0.1 30111 typ host'].join('\r\n')+'\r\n';
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function stats(tier){
  return new Map([
    ['t',{type:'transport',selectedCandidatePairId:'p',dtlsState:'connected'}],
    ['p',{state:'succeeded',nominated:true,bytesSent:112,bytesReceived:109,localCandidateId:'l',remoteCandidateId:'r'}],
    ['l',{protocol:'udp',candidateType:tier?'relay':'host',relayProtocol:tier?'udp':undefined}],
    ['r',{protocol:'udp',candidateType:'host',address:'127.0.0.1',port:30111}]
  ]);
}

test('one data description, no browser SDP or host candidate in the request',()=>{
  const fields=proof.parameters(description);
  assert.deepEqual(Object.keys(fields),['ufrag','password','fingerprint']);
  for(const extra of ['m=video 9 RTP/SAVPF 100','a=mid:0','a=ice-ufrag:xyz'])
    assert.throws(()=>proof.parameters(description+extra));
  for(const s of [description+description,description.replace('30111','10'),
                  description.replace('udp','tcp'),description.replace('host','relay')])
    assert.throws(()=>proof.endpoint(s));
  assert.deepEqual(proof.policyFor(relay,1).iceServers,[{urls:[udp]}]);
  assert.deepEqual(proof.policyFor(direct,0).iceServers,[{urls:['stun:127.0.0.1:30012']}]);
  for(const tier of [0,2,'1'])assert.throws(()=>proof.policyFor(relay,tier));
  for(const urls of ['turn:localhost','turns:localhost?transport=udp',tcp]){
    assert.throws(()=>proof.policyFor({...relay,iceServers:[{urls}]},1));
  }
});

test('actual selected, nominated, bidirectional pair of the requested kind',()=>{
  const peer=proof.endpoint(description);
  for(const tier of [0,1]){
    assert.equal(proof.selected(stats(tier),tier,peer),true);
    assert.equal(proof.selected(stats(tier),1-tier,peer),false);
    for(const [key,changes] of [['t',{dtlsState:'failed'}],['p',{state:'in-progress'}],
        ['p',{nominated:false}],['p',{bytesReceived:0}],['p',{bytesSent:0}],
        ['r',{address:'192.0.2.1'}],['r',{port:30999}],['r',{candidateType:'relay'}],
        ['l',{relayProtocol:'tcp'}],['l',{protocol:'tcp'}]]){
      const s=stats(tier);
      Object.assign(s.get(key),changes);
      assert.equal(proof.selected(s,tier,peer),false);
    }
  }
});

function mock(t,receipt=false){
  const peers=[],sent=[],results=[];
  const original=global.RTCPeerConnection;
  global.RTCPeerConnection=class{
    constructor(p){peers.push(this);this.connectionState='connected';this.route=p;}
    createDataChannel(label){
      assert.equal(label,'avatar-path-v1');
      return this.channel={readyState:'open',send:v=>{this.value=v;}};
    }
    async createOffer(){return {sdp:description};}
    async setLocalDescription(){}
    async setRemoteDescription(){this.channel.onopen();}
    async getStats(){return stats(0);}
    close(){this.closed=(this.closed||0)+1;}
  };
  t.after(()=>{global.RTCPeerConnection=original;});
  const client=proof.client(m=>sent.push(m),r=>results.push(r),receipt);
  const answer=ticket=>client.answer({type:'route_answer',sdp:description,ticket});
  return {client,peers,sent,results,answer};
}
test('stale receipts, interleaved confirmations and wrong payloads cannot authorize a switch',async t=>{
  const {client,peers,sent,results,answer}=mock(t);
  let previous;
  for(const valid of [false,true]){
    const pending=client.confirm(0,direct,()=>true);
    await tick();
    assert.equal(await client.confirm(1,relay,()=>true),false);
    const pc=peers.at(-1),request=sent.at(-1);
    assert.equal(request.type,'route_check');
    assert.equal(request.sdp,undefined);
    answer(previous);
    assert.equal(pc.value,undefined);
    answer(request.ticket);
    await tick();
    assert.equal(pc.value,'check:'+request.ticket);
    await pc.channel.onmessage({data:'ok:'+(valid?request.ticket:'wrong')});
    assert.equal(await pending,valid);
    assert.equal(pc.closed,1);
    assert.deepEqual(sent.at(-1),{type:'route_done',ticket:request.ticket});
    previous=request.ticket;
  }
  assert.deepEqual(results.map(r=>r.ok),[false,true]);
});
test('only successful two-way checks in the dedicated receipt arm are acknowledged',async t=>{
  const {client,peers,sent,answer}=mock(t,true);
  for(const mode of ['wrong','no-return','cancel','ok']){
    const pending=client.confirm(0,direct,()=>true);
    await tick();
    const pc=peers.at(-1),ticket=sent.at(-1).ticket;
    answer(ticket);
    await tick();
    if(mode==='no-return')pc.getStats=async()=>new Map();
    if(mode==='cancel')client.cancel();
    else await pc.channel.onmessage({data:mode==='wrong'?'ok:wrong':'ok:'+ticket});
    assert.equal(await pending,mode==='ok');
    assert.deepEqual(sent.at(-1),{type:'route_done',ticket,...(mode==='ok'?{verified:true}:{})});
    assert.equal(pc.closed,1);
  }
});

test('cancel, disposal, delayed statistics and an exception in eligibility fail closed',async t=>{
  const {client,peers,sent,answer}=mock(t);
  assert.equal(await client.confirm(0,direct,()=>{throw Error('retired');}),false);
  let resolve;
  const pending=client.confirm(0,direct,()=>true);
  await tick();
  const pc=peers[0],ticket=sent[0].ticket;
  pc.getStats=()=>new Promise(done=>{resolve=done;});
  answer(ticket);
  await tick();
  const late=pc.channel.onmessage({data:'ok:'+ticket});
  client.close();client.close();
  assert.equal(await pending,false);
  resolve(stats(0));await late;
  assert.equal(pc.closed,1);
  assert.equal(sent.length,2);
  assert.equal(await client.confirm(0,direct,()=>true),false);
});
test('the full deadline covers a stuck createOffer and closes exactly once',async t=>{
  const {client,peers,sent}=mock(t);
  global.RTCPeerConnection.prototype.createOffer=()=>new Promise(()=>{});
  const pending=client.confirm(0,direct,()=>true);
  assert.equal(await pending,false);
  assert.equal(peers[0].closed,1);
  assert.deepEqual(sent,[]);
});
test('unreachable direct cannot hide UDP relay or count as a vote for it',async()=>{
  const route=api.routeController(),pc={},events=[],attempts=[];
  for(let i=0;i<3;i++)route.choose(config,i,false,'');
  route.attach(pc,0);
  const transport={...api,probeUdp:async()=>true,probeUdpRelay:async()=>{assert.fail('double allocation');}};
  for(const time of [30000,60000]){
    await proof.check(route,pc,time,()=>true,transport,config,r=>events.push(r),
      {confirm:async tier=>{attempts.push(tier);return tier===1;}});
  }
  assert.deepEqual(attempts,[0,1,0,1]);
  assert.deepEqual(events,[1]);
});
test('a transient loss of eligibility during the check aborts the whole round',async()=>{
  const route=api.routeController(),pc={},events=[],attempts=[];
  for(let i=0;i<3;i++)route.choose(config,i,false,'');
  route.attach(pc,0);
  let ready=true;
  for(const time of [30000,60000,90000]){
    await proof.check(route,pc,time,()=>ready,{...api,probeUdp:async()=>true},config,
      r=>events.push(r),{confirm:async(tier,p,eligible)=>{
        attempts.push(tier);
        if(time===60000){ready=false;eligible();ready=true;}
        return true;
      }});
  }
  assert.deepEqual(events,[]);
  assert.deepEqual(attempts,[0,0,0]);
});
