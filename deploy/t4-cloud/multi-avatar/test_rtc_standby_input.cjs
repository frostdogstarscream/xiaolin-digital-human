'use strict';
const assert=require('node:assert/strict');
const {test}=require('node:test');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const {guard}=require('./rtc_standby_input.cjs');
const progress=require('./rtc_media_grace.cjs');

function stats(n){
  return new Map([
    {id:'t',type:'transport',dtlsState:'connected',selectedCandidatePairId:'p'},
    {id:'p',type:'candidate-pair',nominated:true,state:'succeeded',localCandidateId:'l',remoteCandidateId:'r'},
    ...['audio','video'].map((kind,i)=>({id:kind,kind,transportId:'t',type:'inbound-rtp',
      timestamp:n*400,ssrc:i+1,bytesReceived:n*50,packetsReceived:n,framesDecoded:n}))
  ].map(row=>[row.id,row]));
}
function fixture(){
  const state={now:0,owner:true};
  const track=kind=>({kind,readyState:'live',enabled:true,muted:false});
  const tracks=['audio','video'].map(track),input=track('audio');
  const stream={getTracks:()=>tracks};
  const video={srcObject:stream,readyState:4,ownerDocument:{hidden:false},paused:false,ended:false,
    getVideoPlaybackQuality:()=>({totalVideoFrames:state.now/20,droppedVideoFrames:0})};
  const pc={connectionState:'connected',iceConnectionState:'completed',
    getReceivers:()=>tracks.map(track=>({track}))};
  const ws={readyState:1,bufferedAmount:0};
  const mic={owner:ws,active:()=>true,stream:{getAudioTracks:()=>[input]},
    intervals:[],context:Object.assign(new EventTarget(),{state:'running'}),worklet:{port:{}}};
  const q={pc,ws,session:'one',avatarId:'left',wantMic:true,mic,listening:true,wakeState:'waiting'};
  const gate=guard(progress,pc,q,video,()=>state.owner,()=>state.now);
  const arm=()=>{
    for(let n=1;n<=2;n++){
      state.now=n*400;
      assert.equal(gate.begin()(stats(n)),true);
    }
    pc.connectionState='disconnected';
    assert.equal(gate.change(),true);
  };
  return {gate,pc,ws,q,video,mic,input,tracks,state,arm};
}

test('four seconds of changed peer status with advancing audio and video, same actual packet handler',()=>{
  const src=fs.readFileSync(path.join(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2/capture_session.js'),'utf8');
  const env={document:new EventTarget(),navigator:{userAgent:'lab'},performance,setInterval:()=>1,clearInterval(){}};
  vm.runInNewContext(src,env);
  for(const ms of [20,40,100])for(const enabled of [false,true]){
    const {gate,pc,state,mic,q,arm}=fixture(),sent=[];
    const session=new env.AvatarCaptureSession();
    let ready=true;
    session.listen(mic,{listening:()=>q.listening,ready:()=>ready||(enabled&&gate.allowed()),
      send:b=>sent.push(new DataView(b).getUint32(0)),floor:()=>-40,volume:()=>{},latency:{input(){}}});
    const packet=i=>{
      const pcm=new ArrayBuffer(32*ms);new DataView(pcm).setUint32(0,i);
      mic.worklet.port.onmessage({data:{pcm,db:-60,at:state.now}});
    };
    packet(0);
    arm();ready=false;
    for(let i=0;i<4000;i+=ms){
      state.now=800+i;
      if(i&&i%400===0)assert.equal(gate.begin()(stats(2+i/400)),true);
      if(i===1800){pc.connectionState='connecting';assert.equal(gate.change(),true);}
      packet(i/ms+1);
    }
    pc.connectionState='connected';gate.change();ready=true;
    packet(4000/ms+1);mic.stopClock();
    assert.deepEqual(sent,enabled?Array.from({length:4000/ms+2},(_,i)=>i):[0,4000/ms+1]);
  }
});

test('neither the initial connection nor a single sample can grant permission',()=>{
  for(const n of [0,1]){
    const x=fixture();
    if(n)x.gate.begin()(stats(1));
    x.pc.connectionState='disconnected';
    assert.equal(x.gate.change(),false);
    assert.equal(x.gate.allowed(),false);
  }
});
test('only an active, visible and unchanged standby owner can continue, even if it comes back',()=>{
  for(const change of [
    x=>x.q.session='two', x=>x.q.avatarId='right',x=>x.state.owner=false,x=>x.q.pc={},
    x=>x.q.mic={},x=>x.q.ws={},x=>x.q.wantMic=false,x=>x.q.listening=false,x=>x.q.wakeState='checking',
    x=>x.q.provider='live',x=>x.q.userSpeaking=true,x=>x.q.speaking=true,x=>x.q.thinking=true,x=>x.q.coordinating=true,
    x=>x.ws.readyState=2,x=>x.ws.bufferedAmount=16384,x=>x.mic.active=()=>false,x=>x.mic.owner={},
    x=>x.input.muted=true,x=>x.input.enabled=false,x=>x.input.readyState='ended',x=>x.tracks[0].enabled=false,
    x=>x.tracks[1].muted=true,x=>x.video.srcObject={},x=>x.video.paused=true,x=>x.video.ownerDocument.hidden=true,
    x=>x.pc.getReceivers=()=>[],x=>x.pc.iceConnectionState='disconnected',x=>x.pc.connectionState='failed',
    x=>x.pc.connectionState='connected',x=>x.pc.connectionState='closed',x=>x.state.now+=621
  ]){
    const x=fixture();x.arm();change(x);
    assert.equal(x.gate.allowed(),false,String(change));
    x.q.avatarId='left';x.state.owner=true;x.pc.connectionState='disconnected';
    assert.equal(x.gate.allowed(),false);
    assert.equal(x.gate.begin(),null);
  }
});
test('stale reports, route changes and either stopped track revoke eligibility',()=>{
  for(const change of [s=>s.get('p').nominated=false,s=>s.get('t').dtlsState='closed',
    s=>s.get('p').remoteCandidateId='new',s=>s.get('audio').ssrc++,s=>s.get('video').timestamp=800,
    s=>s.get('audio').packetsReceived=2,s=>s.get('video').framesDecoded=2,s=>s.delete('audio')]){
    const x=fixture();x.arm();x.state.now+=400;
    const r=stats(3);change(r);
    assert.equal(x.gate.begin()(r),false);
    assert.equal(x.gate.allowed(),false);
  }
});
test('a missing read, an owner change during it or a late response cannot refresh proof',()=>{
  for(const change of [x=>x.state.now+=181,x=>x.state.owner=false,x=>x.gate.stop(),
    x=>x.pc.connectionState='connecting',x=>x.gate.begin()]){
    const x=fixture();x.arm();x.state.now+=400;
    const pending=x.gate.begin();change(x);
    assert.equal(pending(stats(3)),false);
    assert.equal(x.gate.allowed(),false);
  }
});
test('another disconnect indication cannot extend the six-second bound',()=>{
  const x=fixture();x.arm();
  for(let i=1;i<=14;i++){
    x.state.now+=400;
    assert.equal(x.gate.begin()(stats(i+2)),true);
    assert.equal(x.gate.change(),true);
  }
  x.state.now+=399;
  assert.equal(x.gate.allowed(),true);
  x.state.now++;
  assert.equal(x.gate.allowed(),false);
});

function first(ms=20,override={},offset=40){
  const x=fixture();
  x.state.now=400;
  const report=x.gate.begin();
  assert.equal(report(stats(1)),true);
  x.pc.connectionState='disconnected';
  x.state.now+=offset;
  const prev={at:1000,db:-100,seen:x.state.now,...override};
  const armed=x.gate.defer(ms,prev);
  let clock=1000;
  const next=(db=-100,jump=ms)=>{
    x.state.now+=ms;
    clock+=jump;
    return x.gate.packet(db,clock);
  };
  return Object.assign(x,{next,armed});
}
test('cold entry needs progress after the notice and a quiet boundary, never grants from allowed()',()=>{
  for(const ms of [20,40,100]){
    const x=first(ms);
    assert.equal(x.armed,true);
    for(let i=0;i<200/ms;i++)assert.equal(x.next(),false);
    assert.equal(x.gate.allowed(),false);
    assert.equal(x.gate.begin()(stats(2)),true);
    assert.equal(x.gate.allowed(),false);
    assert.equal(x.next(),true);
    assert.equal(x.next(-24),true);
    assert.equal(x.next(-27),true);
    x.pc.connectionState='connecting';
    assert.equal(x.gate.change(),false);
    assert.equal(x.next(-50),true);
    x.pc.connectionState='connected';
    assert.equal(x.next(),false);
    x.pc.connectionState='disconnected';
    assert.equal(x.next(),false);
  }
});
test('cold entry refuses no evidence, stale or overlapping stats, invalid clock and a loud previous packet',()=>{
  for(const [ms,override,offset] of [[20,{},360],[20,{db:-58}],[20,{db:NaN}],[20,{seen:500}],
       [40,{at:-1}],[20,{seen:350}],[100,{at:Infinity}],[30,{}],[null,{}]]){
    const x=first(ms,override,offset);
    assert.equal(x.armed,false);
    assert.equal(x.next(),false);
  }
  for(const pending of [0,1,2]){
    const {gate,pc,state}=fixture();
    for(let i=1;i<=pending;i++){
      state.now=i*400;
      const accept=gate.begin();
      if(pending===2)assert(accept(stats(i)));
    }
    pc.connectionState='disconnected';
    assert(!gate.defer(20,{at:1000,seen:state.now,db:-100}));
  }
});
test('no clipped tail on a pre-grant onset or an invalid packet sequence',()=>{
  for(const bad of [x=>x.next(-22),x=>x.next(-40),x=>x.next(-100,40),
      x=>x.next(-100,0),x=>x.next(-100,NaN),x=>x.next(NaN)]){
    const x=first();assert(x.armed);
    for(let i=0;i<10;i++)assert(!x.next());
    assert(!bad(x));
    assert.equal(x.gate.begin(),null);
    assert(!x.next());assert(!x.next(-20));
  }
  const x=first();
  for(let i=0;i<10;i++)assert(!x.next());
  assert(x.gate.begin()(stats(2)));
  assert(!x.next(-18));assert(!x.next());
});
test('cold entry cannot survive loss of freshness or changes in ownership, clock, input, control or destination',()=>{
  for(const change of [
    x=>x.state.owner=false,x=>x.q.avatarId='other',x=>x.q.session='other',x=>x.input.enabled=false,
    x=>x.ws.bufferedAmount=1,x=>x.ws.readyState=3,x=>x.tracks[0].muted=true,
    x=>x.video.ownerDocument.hidden=true,x=>x.state.now+=120,x=>x.state.now-=40,x=>x.q.mic=null
  ]){
    const x=first();for(let i=0;i<10;i++)assert(!x.next());
    assert(x.gate.begin()(stats(2)));
    assert(x.next());change(x);assert(!x.next());assert(!x.next());
  }
  const x=first();for(let i=0;i<10;i++)assert(!x.next());
  assert(x.gate.begin()(stats(2)));
  for(let i=0;i<31;i++)assert(x.next());
  assert(!x.next());
});
test('a cold session must reject statistic discontinuities and reads that race the packet handler',()=>{
  for(const mutate of [
    s=>s.get('audio').timestamp=400,s=>s.get('video').ssrc=9,
    s=>s.get('p').localCandidateId='other',s=>s.get('audio').packetsReceived=1,
    s=>s.get('video').framesDecoded=1
  ]){
    const x=first();for(let i=0;i<10;i++)assert(!x.next());
    const s=stats(2);mutate(s);assert(!x.gate.begin()(s));
    assert(!x.next());assert(!x.next());
  }
  const x=first();for(let i=0;i<10;i++)assert(!x.next());
  const accept=x.gate.begin();
  for(let i=0;i<10;i++)assert(!x.next());
  assert(!accept(stats(2)));assert(!x.next());
});
test('recurring cold status cannot reset the expiry or override the six-second ceiling',()=>{
  const x=first();
  for(let n=1;n<=300;n++){
    if(n===80){x.pc.connectionState='connecting';x.gate.change();}
    assert.equal(x.next(),n>10&&n<300);
    if(n%20===10)assert(x.gate.begin()(stats(2+Math.floor(n/20))));
  }
  assert(!x.next());assert.equal(x.gate.begin(),null);
});
