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

function mock(t,receipt=false,refresh=false){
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
  const client=proof.client(m=>sent.push(m),r=>results.push(r),receipt,refresh);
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

// The observer is separate from the live media peer. Never resend the probe.
async function sequence(t,read,{refresh=true,receipt=false,eligible=()=>true}={}){
  const {client,sent,peers,results,answer}=mock(t,receipt,refresh);
  const pending=client.confirm(0,direct,eligible);
  await tick();
  const pc=peers[0],{ticket}=sent[0];
  let reads=0;
  pc.getStats=()=>read(++reads);
  answer(ticket);
  await tick();
  const echo=()=>pc.channel.onmessage({data:'ok:'+ticket});
  await echo();
  return {client,pc,get reads(){return reads;},sent,pending,results,echo};
}
function changed(...options){
  const s=stats(0);
  for(const [key,values]of options)Object.assign(s.get(key),values);
  return s;
}
test('only opt-in checks can settle and early release never overlaps',async t=>{
  for(const opts of [{refresh:false},{refresh:'1'},{receipt:true}]){
    const r=await sequence(t,i=>i>1?stats(0):changed(['p',{state:'in-progress'}]),opts);
    assert.equal(await r.pending,false);
    assert.equal(r.reads,1);
    assert.equal(r.sent.length,2);
    assert.equal(r.sent[1].verified,undefined);
  }
});
test('the first complete snapshot is sufficient, even after a transient ICE state or zero bytes',async t=>{
  for(const patch of [null,{state:'in-progress'},{bytesSent:0},{bytesReceived:0}]){
    const r=await sequence(t,i=>i===1&&patch?changed(['p',patch]):stats(0));
    assert.equal(await r.pending,true);
    assert.equal(r.reads,patch?2:1);
    assert.deepEqual(r.sent.map(p=>p.type),['route_check','route_done']);
    assert.deepEqual(r.sent[1],{type:'route_done',ticket:r.sent[0].ticket});
    assert.equal(r.pc.closed,1);
    assert.equal(r.results.length,1);
  }
});
test('zero counters cannot be combined across samples and a reversal ends the probe',async t=>{
  const r=await sequence(t,i=>changed(['p',i%2?{bytesReceived:0}:{bytesSent:0}]));
  assert.equal(await r.pending,false);
  assert.equal(r.reads,2);
  assert.equal(r.pc.closed,1);
  assert.equal(r.sent.length,2);
});
test('one missing direction still exhausts the bounded retries',async t=>{
  const r=await sequence(t,()=>changed(['p',{bytesReceived:0}]));
  assert.equal(await r.pending,false);
  assert.equal(r.reads,4);
  assert.equal(r.pc.closed,1);
  assert.equal(r.results[0].reason,'unverified');
});
test('terminal, incomplete and wrong path reports never qualify for a retry',async t=>{
  for(const change of [['p',{state:'failed'}],['p',{bytesSent:undefined}],
      ['p',{nominated:false}],['l',{protocol:'tcp'}],['t',{dtlsState:'failed'}],
      ['r',{port:31111}],['l',{candidateType:'relay',relayProtocol:'udp'}]]){
    const r=await sequence(t,i=>i===1?changed(change,['p',{bytesReceived:0}]):stats(0));
    assert.equal(await r.pending,false);
    assert.equal(r.reads,1);
  }
});
test('a different transport, pair or endpoint cannot replace a pending path',async t=>{
  for(const [id,field]of [['t','id'],['t','selectedCandidatePairId'],['p','localCandidateId'],['p','remoteCandidateId']]){
    const r=await sequence(t,i=>{
      if(i===1)return changed(['p',{bytesSent:0}]);
      const s=stats(0),item=s.get(id);
      s.set('new',s.get(item[field]));
      item[field]='new';
      return s;
    });
    assert.equal(await r.pending,false);
    assert.equal(r.reads,2);
  }
});
test('cancellation, repeated echo, loss of eligibility and disposal stop queued reads',async t=>{
  for(const stop of ['cancel','close','echo','interrupt']){
    let awake=false;
    const r=await sequence(t,i=>i===1?changed(['p',{bytesSent:0}]):stats(0),{eligible:()=>!awake});
    if(stop==='interrupt')awake=true;
    else if(stop==='echo')r.echo();
    else r.client[stop]();
    assert.equal(await r.pending,false);
    await new Promise(done=>setTimeout(done,80));
    assert.equal(r.reads,1);
    assert.equal(r.pc.closed,1);
    assert.equal(r.results.length,1);
    assert.equal(r.sent.length,2);
  }
});
test('a hung refresh shares the original full deadline, late success cannot vote',async t=>{
  let resolve;
  const r=await sequence(t,i=>i===1?changed(['p',{bytesReceived:0}]):new Promise(done=>{resolve=done;}));
  assert.equal(await r.pending,false);
  assert.equal(r.reads,2);
  resolve(stats(0));
  await tick();
  assert.equal(r.pc.closed,1);
  assert.equal(r.results.length,1);
  assert.equal(r.sent.length,2);
  assert.ok(['timeout','ineligible'].includes(r.results[0].reason));
});

test('both directions must contain a valid integral byte count in one report',()=>{
  for(const tier of [0,1]){
    for(const field of ['bytesSent','bytesReceived']){
      for(const bad of [true,'10',.5,Infinity,NaN,-1,Number.MAX_SAFE_INTEGER+1]){
        const s=stats(tier);
        s.get('p')[field]=bad;
        assert.equal(proof.selected(s,tier,{address:'127.0.0.1',port:30111}),false);
      }
    }
  }
});

test('a measurement contradicting its own key, record kind or transport is unusable',()=>{
  for(const [key,values]of [
    ['p',{id:'wrong'}],['p',{type:'transport'}],['l',{type:'remote-candidate'}],
    ['r',{id:'wrong'}],['t',{id:'wrong'}],['p',{transportId:'other'}],
    ['l',{transportId:'other'}],['r',{transportId:'other'}]
  ]){
    assert.equal(proof.selected(changed([key,values]),0,{address:'127.0.0.1',port:30111}),false);
  }
});

test('an in-progress snapshot is copied before a reused report changes path',async t=>{
  const same = changed(['p',{state:'in-progress'}]);
  const result=await sequence(t,i=>{
    if(i===2){
      same.set('other',{...same.get('l')});
      Object.assign(same.get('p'),{state:'succeeded',localCandidateId:'other'});
    }
    return same;
  });
  assert.equal(await result.pending,false);
  assert.equal(result.reads,2);
  assert.equal(result.pc.closed,1);
});

test('a later vote cannot borrow progress from another transport key or rolled-back counters',async t=>{
  for(const variant of ['transport','incoming','outgoing','clock','stale','kind']){
    const result=await sequence(t,i=>{
      const s=changed(['p',{timestamp:i===1?72:146}]);
      if(i===1){s.get('p').state='in-progress';return s;}
      if(variant==='transport'){s.set('other',s.get('t'));s.delete('t');}
      if(variant==='incoming')s.get('p').bytesReceived--;
      if(variant==='outgoing')s.get('p').bytesSent--;
      if(variant==='clock')s.get('p').timestamp=71;
      if(variant==='stale')s.get('p').timestamp=72;
      if(variant==='kind')s.get('l').candidateType='srflx';
      return s;
    });
    assert.equal(await result.pending,false,variant);
    assert.equal(result.reads,2);
    assert.equal(result.pc.closed,1);
  }
});

test('a real transient state with static positive counters may settle on a newer reading',async t=>{
  const result=await sequence(t,i=>changed(['p',{timestamp:70*i,state:i===1?'in-progress':'succeeded'}]));
  assert.equal(await result.pending,true);
  assert.equal(result.reads,2);
  assert.equal(result.pc.closed,1);
  assert.equal(result.sent.length,2);
});

test('reselecting the same pair during a post-echo retry cannot earn a vote',async t=>{
  for(const [first,second] of [[1,3],[4,1],[1,undefined],[undefined,2],[3,3],[0,0],[undefined,undefined]]){
    const r=await sequence(t,n=>changed(
      ['t',{selectedCandidatePairChanges:n===1?first:second}],
      ['p',{state:n===1?'in-progress':'succeeded',timestamp:n*63}]));
    assert.equal(await r.pending,first===second);
    assert.equal(r.reads,2);
    assert.equal(r.pc.closed,1);
  }
});

test('invalid selection counters cannot authorize direct or relay paths',()=>{
  for(const tier of [0,1])for(const value of [true,'1',1.2,null,NaN,-1,Infinity,Number.MAX_SAFE_INTEGER+1]){
    const data=stats(tier);
    data.get('t').selectedCandidatePairChanges=value;
    assert.equal(proof.selected(data,tier,{address:'127.0.0.1',port:30111}),false);
  }
});
