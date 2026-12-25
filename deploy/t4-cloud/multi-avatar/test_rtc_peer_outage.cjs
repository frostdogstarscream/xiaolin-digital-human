'use strict';
const assert=require('node:assert/strict');
const test=require('node:test');
const vm=require('node:vm');
const fs=require('node:fs');
const path=require('node:path');
const {install,exerciseOutage}=require('./rtc_peer_outage.cjs');
const app=fs.readFileSync(path.join(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2/rtc_transport.js'),'utf8');

function fixture(arm,scenario,pick,origin='https://127.0.0.1:6445'){
  const timers=new Map();
  let tick=0,n=0;
  const setTimeout=(fn,ms)=>{timers.set(++n,{at:tick+ms,fn});return n;};
  const clearTimeout=id=>timers.delete(id);
  const advance=async ms=>{
    const until=tick+ms;
    for(;;){
      await new Promise(resolve=>setImmediate(resolve));
      const next=[...timers].filter(([,row])=>row.at<=until).sort((a,b)=>a[1].at-b[1].at)[0];
      if(!next)break;
      const [id,row]=next;timers.delete(id);tick=row.at;row.fn();
    }
    tick=until;
  };
  const demo={listening:true,ready:true,wakeState:'waiting',ws:{readyState:1}};
  class Native extends EventTarget{
    constructor(tier){super();this.tier=tier;}
    getTransceivers(){return [{receiver:{track:{kind:'video'}}}];}
    getConfiguration(){return this.tier===1?{iceServers:[]}:
      {iceTransportPolicy:'relay',iceServers:[{urls:['turn:example.invalid?transport='+(this.tier===2?'udp':'tcp')]}]};}
    get connectionState(){return this.closed?'closed':'connected';}
    async setLocalDescription(){
      this.onconnectionstatechange();
      this.dispatchEvent(new Event('connectionstatechange'));
    }
    close(){this.closed=true;}
    async getStats(){
      return new Map([['transport',{type:'transport',selectedCandidatePairId:'pair'}],
        ['pair',{state:'succeeded',nominated:true,localCandidateId:'m'}],
        ['m',{protocol:'udp',candidateType:pick||(this.tier===1?'prflx':'relay'),relayProtocol:this.tier===2?'udp':'tcp'}]]);
    }
  }
  const context=vm.createContext({location:{origin},document:{hidden:false,querySelector:()=>({
    requestVideoFrameCallback:fn=>setTimeout(fn,20)})},performance:{now:()=>tick},
    qwenDemo:demo,RTCPeerConnection:Native,setTimeout,clearTimeout,DOMException});
  context.top=context.window=context;
  vm.runInContext(app,context);
  vm.runInContext('('+install.toString()+')('+JSON.stringify(scenario)+')',context);
  async function start(){
    const create=tier=>new context.RTCPeerConnection(tier);
    if(scenario==='second'){
      const first=create(1);
      await assert.rejects(first.setLocalDescription(),/Controlled/);
      first.close();
    }
    const pc=demo.pc=create(scenario==='second'?2:1);
    if(arm)demo.peerDeadline=context.AvatarTransport.peerDeadline(pc,()=>demo.pc===pc,()=>pc.close(),()=>{});
    pc.onconnectionstatechange=()=>{demo.ready=pc.connectionState==='connected';demo.peerDeadline?.observe();};
    await pc.setLocalDescription();
    return pc;
  }
  return {start,advance,context,Native};
}

test('fixture accepts only its disposable URL and known scenarios',async()=>{
  for(const name of ['linger','x']){
    const local=fixture(true,name,null,'https://elsewhere.invalid');
    assert.equal(local.context.RTCPeerConnection,local.Native);
  }
  await assert.rejects(exerciseOutage({},'unknown'),/Unknown/);
  const p={addInitScript:async()=>{},goto:async()=>assert.fail('navigated')};
  await exerciseOutage(p,'blink');
  await assert.rejects(p.goto('https://elsewhere.invalid/'),/Unexpected/);
});

test('real transport timer and page-only notifications bound just the selected peer',async()=>{
  for(const name of ['blink','linger','second'])for(const arm of [true,false]){
    const b=fixture(arm,name);
    const pc=await b.start();
    await b.advance(2000);
    const e=b.context.trialEvents.at(-1);
    assert.equal(e.connectingMs-e.outageMs,1800);
    assert.equal(e.selected,name==='second'?'udp':'prflx');
    assert.equal(e.armed,arm);
    assert.equal(pc.connectionState,'connecting');
    await b.advance(9000);
    const closed=arm && name!=='blink';
    assert.equal(e.checkedMs-e.outageMs,name==='blink'?4000:10000);
    assert.equal(pc.connectionState,closed?'closed':'connected');
    assert(!Object.hasOwn(pc,'connectionState'));
    assert.equal(e.closedMs!=null,closed);
    if(closed)assert.equal(e.closedMs-e.outageMs,6000);
    else assert.equal(e.restoredMs,e.checkedMs);
    assert.equal(b.context.outageRefused,undefined);
  }
});

test('a real candidate mismatch refuses the intervention',async()=>{
  const b=fixture(true,'linger','host');
  const pc=await b.start();
  await b.advance(12000);
  assert.equal(b.context.outageRefused,true);
  assert.equal(pc.connectionState,'connected');
  assert.equal(b.context.trialEvents[0].outageMs,undefined);
});
