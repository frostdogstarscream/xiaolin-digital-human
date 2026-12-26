'use strict';
// Execute the real demo handlers with in-memory browser, timers and transports.
// No sockets, microphone, browser profile, model or production entry point.
const assert=require('node:assert/strict');
const test=require('node:test');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const read=name=>fs.readFileSync(path.join(__dirname,name),'utf8');
const source=read('demo.js');
function section(start,end){
  const i=source.indexOf(start),j=source.indexOf(end,i+start.length);
  assert(i>=0&&j>i,'missing handler '+start);
  return source.slice(i,j);
}
const tested=[
  section('// Browser policy','const capture=new'),
  section('function touchActivity()','/* ================= ADMIN'),
  section('let reconnectTimer=','function row(role'),
  section('async function connectRtc(','function waitListener('),
  section('function waitListener(','/* ================= FAY & TASK'),
  section('function controlConnect()',"$('#question').onsubmit"),
  section('function triggerManualInterrupt()',"$('#interrupt').onclick")
].join('\n');
const defer=()=>new Promise(resolve=>setImmediate(resolve));
const mockSdp=['m=application 9 UDP/DTLS/SCTP webrtc-datachannel','a=mid:0','a=ice-ufrag:abcd',
  'a=ice-pwd:'+'y'.repeat(24),'a=fingerprint:sha-256 '+'AC:'.repeat(31)+'AC',
  'a=candidate:1 1 udp 123 127.0.0.1 30303 typ host'].join('\r\n')+'\r\n';

function browser({origin='https://127.0.0.1:6445',proof=true,recovery=true,module=true,pinned=false,deadline=false,grace=false,playoutMeter=false}={}){
  const empty=()=>{},elements=new Map(),timers=new Map(),visible=new Set();
  const signals=[],streams=[],preflights=[],offers=[];
  let now=0,counter=0,nextTicket=0;
  const later=(fn,ms)=>{const id=++counter;timers.set(id,{fn,at:now+ms});return id;};
  const every=(fn,ms)=>{
    const id=++counter;
    timers.set(id,{fn,ms,at:now+ms});return id;
  };
  const remove=id=>timers.delete(id);
  async function advance(ms){
    const goal=now+ms;
    while(true){
      const entry=[...timers.entries()].filter(([,v])=>v.at<=goal).sort((a,b)=>a[1].at-b[1].at)[0];
      if(!entry)break;
      const [id,event]=entry;now=event.at;
      if(event.ms)event.at=now+event.ms;else timers.delete(id);
      event.fn();await defer();
    }
    now=goal;
  }
  const document={hidden:false,documentElement:{dataset:{presenter:'fictional'}},
    addEventListener:(name,fn)=>{if(name==='visibilitychange')visible.add(fn);},
    removeEventListener:(name,fn)=>{if(name==='visibilitychange')visible.delete(fn);},
    querySelector:key=>{
      if(!elements.has(key))elements.set(key,{classList:{add:empty,toggle:empty,remove:empty},textContent:''});
      return elements.get(key);
    }};
  const config={smartRouting:true,relayRecovery:recovery,retryConnectedMedia:true,
    iceServers:[{urls:['stun:127.0.0.1:31200','turn:127.0.0.1:31201?transport=udp','turn:127.0.0.1:31202?transport=tcp']}]};
  if(deadline)config.peerDeadline=deadline;
  if(grace)config.mediaGrace=grace;
  if(proof)config.pathProof=true;
  if(playoutMeter)config.playoutMeter=playoutMeter;
  class Wire {
    static OPEN=1;
    constructor(){signals.push(this);this.readyState=1;this.messages=[];this.closed=0;}
    event(type,data={}){return this.onmessage?.({data:JSON.stringify({type,...data})});}
    send(value){this.messages.push(JSON.parse(value));}
    close(){this.readyState=3;this.closed++;}
  }
  class Peer extends EventTarget{
    constructor(policy){
      super();this.policy=policy;this.closed=0;
      this.relay=policy.iceTransportPolicy==='relay';
      this.tier=this.relay?(policy.iceServers[0].urls[0].endsWith('=tcp')?2:1):0;
      this.iceGatheringState='complete';this.connectionState='new';
    }
    addTransceiver(kind){if(kind==='audio')streams.push(this);}
    createDataChannel(){
      preflights.push(this);
      this.channel={readyState:'open',send:msg=>{
        assert.match(msg,/^check:[\da-f]{32}$/);
        queueMicrotask(()=>this.channel.onmessage?.({data:'ok:'+msg.slice(6)}));
      }};
      return this.channel;
    }
    async createOffer(){
      return {type:'offer',sdp:this.channel?mockSdp:
         'a=candidate:1 1 udp 3 127.0.0.1 30301 typ '+(this.relay?'relay':'host')+'\r\n'};
    }
    async setLocalDescription(value){this.localDescription=value;}
    async setRemoteDescription(value){
      this.remoteDescription=value;
      this.connectionState='connected';
      this.onconnectionstatechange?.();
      this.channel?.onopen?.();
    }
    fail(){this.connectionState='failed';this.onconnectionstatechange?.();}
    close(){this.closed++;this.connectionState='closed';}
    async getStats(){
      return new Map([
        ['t',{type:'transport',dtlsState:'connected',selectedCandidatePairId:'pair'}],
        ['pair',{state:'succeeded',nominated:true,bytesSent:40,bytesReceived:32,localCandidateId:'a',remoteCandidateId:'b'}],
        ['a',{protocol:'udp',candidateType:this.relay?'relay':'host',relayProtocol:this.relay?'udp':undefined}],
        ['b',{protocol:'udp',candidateType:'host',address:'127.0.0.1',port:30303}]]);
    }
  }
  const location=new URL(origin+'/'+(pinned?'?rtc_route=tcp':''));
  const context=vm.createContext({URL,URLSearchParams,document,location,
    navigator:{userAgent:'test'},history:{replaceState:empty},WebSocket:Wire,RTCPeerConnection:Peer,
    MediaStream:class{},performance:{now:()=>now},crypto:{getRandomValues:a=>a.fill(++nextTicket)},
    setTimeout:later,clearTimeout:remove,setInterval:every,clearInterval:remove,
    async fetch(url,options){
      if(url==='/api/rtc-config')return {ok:true,json:async()=>config};
      assert.equal(url,'/api/offer');
      offers.push(JSON.parse(options.body));
      return {ok:true,json:async()=>({type:'answer',sdp:'fixture'})};
    },capture:{stop:empty,start:async({prepare})=>prepare({active:()=>true,context:{currentTime:0},stream:{getAudioTracks:()=>[]}}),
      openGraph:async()=>true,waitForReady:async()=>true,listen(mic,active){this.active=active;}},
    beginCaption:empty,seedVoice:()=>false,sound:empty,attachReplyMeter:empty,stopCaption:empty,updateHoloPromptText:empty,refreshMicMeterUI:empty,updateControls:empty,
    row:empty,applySettings:empty,applyFaySummary:empty,applyAvatarState:empty,tryAutoEnterHolo:empty,
    clearWorkbench:empty,captionTrack:null,subtitleNodes:null,latency:{event:empty,reset:empty,history:[]},currentWakeWord:()=> 'sample'});
  context.window=context;
  vm.runInContext(read('rtc_transport.js'),context);
  if(module)vm.runInContext(read('rtc_path_proof.js'),context);
  if(module&&grace)vm.runInContext(read('rtc_media_grace.js'),context);
  const net={direct:false,relay:true};
  context.AvatarTransport.probeUdp=async()=>net.direct;
  context.AvatarTransport.probeUdpRelay=async()=>net.relay;
  vm.runInContext(tested+'\ncontrolConnect();',context);
  const demo=context.qwenDemo;
  async function ready(){
    const w=signals.at(-1);
    await w.event('ready',{session_id:'virtual-'+signals.length,avatar_id:'fictional'});
    assert(demo.ready);
    await w.event('wake_state',{state:'waiting',listening:true});
    return w;
  }
  async function tcp(){
    if(!pinned){
      for(const i of [0,1]){
        await ready();
        const pc=demo.pc;
        assert.equal(pc.tier,i);
        pc.fail();
        await advance(1500*(i+1));
        assert.equal(pc.closed,1);
      }
    }
    const w=await ready();
    assert.equal(demo.pc.tier,2);
    await advance(20000);
    return w;
  }
  async function begin(){
    await advance(30000);
    const request=demo.checkRoute();
    await defer();
    return {request,wire:signals.at(-1),message:signals.at(-1).messages.at(-1)};
  }
  async function reply({request,wire,message}){
    assert.equal(message?.type,'route_check');
    await wire.event('route_answer',{ticket:message.ticket,sdp:mockSdp});
    await request;
    assert.equal(wire.messages.at(-1).type,'route_done');
    assert.equal(preflights.at(-1).closed,1);
  }
  function visibility(hidden){
    document.hidden=hidden;
    for(const f of visible)f();
  }
  return {context,demo,net,streams,signals,preflights,offers,visible,visibility,
          timers,advance,tcp,ready,begin,reply};
}

test('default recovery is unchanged; a missing client, wrong origin or missing prerequisite cannot promote',async()=>{
  for(const setup of [{proof:false},{module:false},{origin:'https://invalid.example'},{recovery:false},{pinned:true}]){
    const b=browser(setup);
    const wire=await b.tcp();
    const current=b.demo.pc;
    for(let n=0;n<2;n++){await b.advance(30000);await b.demo.checkRoute?.();}
    assert.equal(b.preflights.length,0);
    assert.equal(wire.messages.length,0);
    assert.equal(current.closed,setup.proof===false?1:0);
    assert(b.streams.every(p=>!Object.hasOwn(p.policy,'pathProof')));
    b.context.releaseMedia();
    assert.equal(b.visible.size,0);
  }
});

test('two like-for-like votes through controlConnect request one fresh offer and keep stale answers out of the event log',async()=>{
  for(const direct of [true,false]){
    const b=browser();
    b.net.direct=direct;
    const wire=await b.tcp();
    const oldHandler=wire.onmessage;
    const first=await b.begin();
    assert.equal(first.message.tier,direct?0:1);
    assert(!('sdp'in first.message));
    await wire.event('route_answer',{ticket:'old',sdp:'not-an-answer'});
    assert(!b.preflights[0].remoteDescription);
    await b.reply(first);
    assert.equal(b.demo.pc.tier,2);
    const second=await b.begin();
    await wire.event('route_answer',{ticket:first.message.ticket,sdp:mockSdp});
    assert(!b.preflights[1].remoteDescription);
    await b.reply(second);
    assert.equal(b.demo.pc,null);
    assert.equal(wire.closed,1);
    await b.advance(1499);
    assert.equal(b.signals.length,3);
    await b.advance(1);
    assert.equal(b.signals.length,4);
    await b.ready();
    assert.equal(b.demo.pc.tier,direct?0:1);
    assert.equal(b.offers.length,4);
    await oldHandler({data:JSON.stringify({type:'route_answer',ticket:second.message.ticket,sdp:mockSdp})});
    assert(!b.demo.events.some(e=>e.type==='route_answer'));
    assert(b.offers.every(e=>!e.sdp.includes('application')));
    b.context.releaseMedia();
    assert.equal(b.visible.size,0);
    assert(b.streams.every(p=>p.closed===1));
  }
});

test('a speech event or hidden interval shorter than the 75 ms poll cancels an in-flight second vote',async()=>{
  for(const change of ['wake','speech','hidden']){
    const b=browser();
    const wire=await b.tcp();
    const live=b.demo.pc;
    await b.reply(await b.begin());
    const second=await b.begin();
    if(change==='hidden'){b.visibility(true);b.visibility(false);}
    else{
      await wire.event(change==='wake'?'wake_detected':'speech_started');
      await wire.event('wake_state',{state:'waiting',listening:true});
    }
    await b.reply(second);
    assert.equal(live.closed,0,change+' must preserve active stream');
    assert.equal(b.demo.pc,live);
    assert.equal(b.signals.length,3);
    assert.equal(b.preflights.length,2);
    assert(!b.preflights[1].remoteDescription);
    await b.reply(await b.begin());
    assert.equal(b.demo.pc,live);
    await b.reply(await b.begin());
    assert.equal(live.closed,1);
    assert.equal(b.visible.size,0);
  }
});

test('do not combine votes across a wake cycle or a settings change',async()=>{
  for(const event of ['wake_state','provider_ready','settings_changed','avatar_changed']){
    const b=browser();
    const wire=await b.tcp(),live=b.demo.pc;
    await b.reply(await b.begin());
    await wire.event(event,{state:'checking'});
    if(event==='provider_ready')await wire.event('provider_stopped',{listening:true});
    await wire.event('wake_state',{state:'waiting',listening:true});
    await b.reply(await b.begin());
    assert.equal(live.closed,0,event+' must require two fresh votes');
    b.context.releaseMedia();
    assert.equal(b.visible.size,0);
  }
});

test('a hidden interval while STUN is pending never authorizes a different relay probe',async()=>{
  const b=browser();
  const wire=await b.tcp();
  let resolve;
  b.context.AvatarTransport.probeUdp=()=>new Promise(done=>{resolve=done;});
  const before=await b.begin();
  b.visibility(true);b.visibility(false);
  resolve(false);await defer();
  assert.equal(b.preflights.length,0);
  await before.request;
  assert.equal(wire.messages.length,0);
  b.context.releaseMedia();
});

test('disposal closes the temporary peer once and stale signaling cannot trigger reconnect',async()=>{
  const b=browser();
  const w=await b.tcp();
  const live=b.demo.pc,handler=w.onmessage;
  const round=await b.begin();
  b.context.releaseMedia();b.context.releaseMedia();
  await handler({data:JSON.stringify({type:'route_answer',ticket:round.message.ticket,sdp:mockSdp})});
  await round.request;
  assert.equal(live.closed,1);
  assert.equal(b.preflights[0].closed,1);
  assert(!b.preflights[0].remoteDescription);
  assert.deepEqual(w.messages.map(x=>x.type),['route_check','route_done']);
  assert.equal(b.visible.size,0);
  await b.advance(40000);
  assert.equal(b.signals.length,3);
  assert.equal(b.timers.size,0);
});

test('a pending second check is cancelled by microphone, stop, user text or manual interrupt',async()=>{
  for(const action of ['loud','quiet','stop','type','manual','lost','paused']){
    const b=browser(),wire=await b.tcp(),live=b.demo.pc;
    b.demo.settings={listen_db_threshold:-36};
    await b.context.startMic({autoRestore:true});
    await wire.event('wake_state',{state:'waiting',listening:true});
    await b.reply(await b.begin());
    const round=await b.begin();
    assert.equal(round.message?.type,'route_check');
    if(action==='loud'||action==='quiet')b.context.capture.active.volume(action==='loud'?-36:-37);
    if(action==='stop')b.context.stopMic(true);
    if(action==='type')await b.context.askViaStage('fictional');
    if(action==='manual')b.context.triggerManualInterrupt();
    if(action==='lost')b.context.captureLost();
    if(action==='paused')await wire.event('wake_state',{state:'waiting',listening:false});
    if(action==='quiet'){
      await b.reply(round);
      assert.equal(live.closed,1);
    }else{
      await wire.event('route_answer',{ticket:round.message.ticket,sdp:mockSdp});
      await round.request;
      assert.equal(live.closed,0,action);
      assert.equal(b.preflights[1].closed,1);
      assert(!b.preflights[1].remoteDescription);
      assert.equal(wire.messages.filter(m=>m.type==='route_done').length,2);
      if(['stop','lost','paused'].includes(action)){
        await b.advance(30000);
        const request=b.demo.checkRoute();
        await defer();
        assert.equal(b.preflights.length,2,'listening has stopped');
        await request;
      }
    }
    b.context.releaseMedia();
    assert.equal(b.visible.size,0);
  }
});

test('same-task utterance end, user text, response start or interrupt invalidates an existing vote',async()=>{
  for(const type of ['speech_stopped','user_text','response_started','interrupted']){
    const b=browser(),wire=await b.tcp(),live=b.demo.pc;
    await b.reply(await b.begin());
    await wire.event(type,{response_id:'test',item_id:'test',text:'fixture'});
    await wire.event('wake_state',{state:'waiting',listening:true});
    await b.reply(await b.begin());
    assert.equal(live.closed,0,type);
    b.context.releaseMedia();
  }
});

test('repeated waiting notices while already listening do not indefinitely postpone checks',async()=>{
  const b=browser(),wire=await b.tcp(),live=b.demo.pc;
  await b.reply(await b.begin());
  const round=await b.begin();
  await wire.event('wake_state',{state:'waiting',listening:true});
  await b.reply(round);
  assert.equal(live.closed,1);
});

test('the optional playout observation attaches only to an isolated stream and never passes into RTCConfiguration',async()=>{
  for(const [flag,origin,expected] of [[true,undefined,1],[false,undefined,0],['1',undefined,0],
      [true,'https://invalid.example',0],[true,'https://127.0.0.1:6444',0]]){
    const b=browser({origin,playoutMeter:flag,proof:false,recovery:false});
    const traced=[];
    b.context.AvatarPerformance={tracePlayout:p=>traced.push(p)};
    await b.ready();
    assert.equal(traced.length,expected);
    if(expected)assert.equal(traced[0],b.demo.pc);
    assert.ok(!Object.hasOwn(b.demo.pc.policy,'playoutMeter'));
  }
  const older=browser({playoutMeter:true,proof:false,recovery:false});
  await older.ready();
  assert.equal(older.demo.pc.connectionState,'connected');
});

// Keep the original control in the fixture. It clears the six-second check
// when the state changes to "connecting" and no further event follows.
const change=(b,state)=>{
  b.demo.pc.connectionState=state;
  b.demo.pc.onconnectionstatechange();
};
test('a second nonconnected state cannot strand a peer past the six second budget', async()=>{
  for(const setup of [{deadline:true},{deadline:false},{deadline:1},
      {deadline:true,origin:'https://example.invalid'},{deadline:true,recovery:false}]){
    const b=browser({...setup,proof:false});
    await b.ready();
    const old=b.demo.pc;
    assert(!('peerDeadline' in old.policy));
    change(b,'disconnected');await b.advance(1800);
    change(b,'connecting');await b.advance(4199);
    assert.equal(old.closed,0);
    const enabled=setup.deadline===true && !setup.origin && setup.recovery!==false;
    await b.advance(1);
    assert.equal(old.closed,+enabled);
    await b.advance(1500);
    assert.equal(b.signals.length,1+Number(enabled));
    if(enabled){
      await b.ready();
      assert.equal(b.demo.pc.tier,1);
      await b.advance(60000);
      assert.equal(b.signals.length,2);
    }else{
      await b.advance(90000);
      assert.equal(b.signals.length,1);
    }
  }
});

test('flapping cannot reset retries before twenty continuous seconds of recovery',async()=>{
  const b=browser({proof:false,deadline:true});
  const retries=()=>vm.runInContext('reconnectAttempts',b.context);
  await b.ready();b.demo.pc.fail();await b.advance(1500);await b.ready();
  assert.equal(retries(),1);
  await b.advance(15500);change(b,'disconnected');
  await b.advance(4100);change(b,'connected');
  await b.advance(500);assert.equal(retries(),1);
  change(b,'connected');await b.advance(19499);assert.equal(retries(),1);
  await b.advance(1);assert.equal(retries(),0);
  assert.equal(b.signals.length,2);
});

test('an outage can be cancelled just before expiry and retries cannot evade the cap',async()=>{
  const b=browser({proof:false,deadline:true});
  for(let i=0;i<4;i++){
    await b.ready();
    const old=b.demo.pc;
    change(b,'disconnected');await b.advance(5999);change(b,'connected');
    await b.advance(5);assert.equal(old.closed,0);
    change(b,'connecting');await b.advance(4899);change(b,'disconnected');
    await b.advance(1101);assert.equal(old.closed,1);
    await b.advance(1500*(i+1));
  }
  assert.equal(b.signals.length,4);
  assert.deepEqual(b.streams.map(pc=>pc.tier),[0,1,2,2]);
  assert.equal(b.demo.pc,null);
});

test('detached state callbacks and expired timers cannot close a replacement',async()=>{
  const b=browser({deadline:true,proof:false});
  await b.ready();
  const old=b.demo.pc;
  change(b,'disconnected');
  const notify=old.onconnectionstatechange;
  const queued=[...b.timers.values()].map(t=>t.fn);
  old.fail();await b.advance(1500);await b.ready();
  const replacement=b.demo.pc;
  notify();
  for(const fn of queued)fn();
  await b.advance(24000);
  assert.equal(b.demo.pc,replacement);
  assert.equal(old.closed,1);
  assert.equal(replacement.closed,0);
  assert.equal(b.signals.length,2);
});

function asCharacter(b, role) {
  const ctx=b.context;
  if (!ctx.document.querySelectorAll) {
    ctx.document.querySelectorAll=()=>[];
    ctx.document.querySelector('#avatar-choice').options=[];
    ctx.document.querySelector('#wake-presets-row').replaceChildren=()=>{};
    for(const key of ['#poster-fallback','#workbench-drawer'])
      ctx.document.querySelector(key).classList.contains=()=>true;
    ctx.renderHoloSamples=ctx.bindWakePresetButtons=()=>{};
    vm.runInContext(section('function applyAvatarState(', 'async function switchAvatar('),ctx);
  }
  ctx.applyAvatarState(role,[{id:'fixture-a'},{id:'fixture-b'}]);
  assert.equal(b.demo.avatarId,role);
}

test('a reused peer requires two new ordinary route votes after changing roles',async()=>{
  for (const direct of [true,false]) {
    const b=browser({proof:false});
    await b.tcp();
    const pc=b.demo.pc;
    b.net.direct=direct;
    asCharacter(b,'fixture-a');
    await (await b.begin()).request;
    asCharacter(b,'fixture-b');
    await (await b.begin()).request;
    assert.equal(pc.closed,0,'vote from another role');
    await (await b.begin()).request;
    assert.equal(pc.closed,1,'fresh votes should still work');
    b.context.releaseMedia();
  }
});

test('pending direct and relay probes cannot vote after switching away and back',async()=>{
  for (const method of ['probeUdp','probeUdpRelay']) {
    const b=browser({proof:false});
    await b.tcp();
    const pc=b.demo.pc;
    asCharacter(b,'fixture-a');
    b.net.direct=method==='probeUdp';
    await (await b.begin()).request;
    const prior=b.context.AvatarTransport[method];
    let done;
    b.context.AvatarTransport[method]=()=>new Promise(resolve=>{done=resolve;});
    const {request}=await b.begin();
    asCharacter(b,'fixture-b');
    asCharacter(b,'fixture-a');
    done(true);
    await request;
    assert.equal(pc.closed,0,'old owner cannot close this peer');
    b.context.AvatarTransport[method]=prior;
    await (await b.begin()).request;
    assert.equal(pc.closed,0,'pending vote cannot combine with a fresh vote');
    await (await b.begin()).request;
    assert.equal(pc.closed,1);
    b.context.releaseMedia();
  }
});

test('refreshing the same role keeps its valid votes',async()=>{
  const b=browser({proof:false});
  await b.tcp();
  const pc=b.demo.pc;
  asCharacter(b,'fixture-a');
  await (await b.begin()).request;
  asCharacter(b,'fixture-a');
  await (await b.begin()).request;
  assert.equal(pc.closed,1);
  b.context.releaseMedia();
});

test('a late negative direct result after reuse cannot allocate a relay for the old request',async()=>{
  const b=browser({proof:false});
  await b.tcp();
  asCharacter(b,'fixture-a');
  let done, attempts=0;
  b.context.AvatarTransport.probeUdp=()=>new Promise(resolve=>{done=resolve;});
  b.context.AvatarTransport.probeUdpRelay=async()=>{attempts++;return true;};
  const {request}=await b.begin();
  asCharacter(b,'fixture-b');
  done(false);
  await request;
  assert.equal(attempts,0);
  b.context.releaseMedia();
});

test('a local role change also cancels verified-path evidence before the server notice',async()=>{
  const b=browser();
  await b.tcp();
  const pc=b.demo.pc;
  asCharacter(b,'fixture-a');
  await b.reply(await b.begin());
  asCharacter(b,'fixture-b');
  await b.reply(await b.begin());
  assert.equal(pc.closed,0);
  await b.reply(await b.begin());
  assert.equal(pc.closed,1);
  b.context.releaseMedia();
});

// Real page handlers with a deterministic two-track source. No camera or mic.
async function standby(options={}){
  const b=browser({proof:false,deadline:true,grace:true,...options});
  const ws=await b.ready();
  ws.bufferedAmount=0;
  const pc=b.demo.pc,video=b.context.document.querySelector('#avatar');
  assert(!('mediaGrace' in pc.policy));
  const tracks=['audio','video'].map(kind=>({kind,readyState:'live',enabled:true,muted:false}));
  let n=0;
  Object.assign(video,{ownerDocument:b.context.document,paused:false,ended:false,readyState:4,
    getVideoPlaybackQuality:()=>({totalVideoFrames:n,droppedVideoFrames:0})});
  video.srcObject.getTracks=()=>tracks;
  pc.getReceivers=()=>tracks.map(track=>({track}));
  pc.iceConnectionState='completed';
  pc.getStats=async()=>{
    ++n;
    return new Map([
      {id:'t',type:'transport',dtlsState:'connected',selectedCandidatePairId:'pair'},
      {id:'pair',type:'candidate-pair',nominated:true,state:'succeeded',localCandidateId:'l',remoteCandidateId:'r'},
      ...tracks.map(({kind})=>({id:kind,kind,type:'inbound-rtp',transportId:'t',
        bytesReceived:n*50,packetsReceived:n,framesDecoded:n,
        ssrc:kind==='audio'?1:2,timestamp:n*400}))
    ].map(r=>[r.id,r]));
  };
  return Object.assign(b,{pc,ws,video,tracks,reads:()=>n});
}

test('only an explicit isolated paired-media trial may hold a playing peer beyond 6s',async()=>{
  for(const options of [{grace:false},{grace:1},{module:false},{origin:'https://example.invalid'},
                        {recovery:false},{deadline:false},{}]){
    const b=await standby(options);
    await b.advance(25000);
    assert.equal(b.reads(),0);
    change(b,'disconnected');
    await b.advance(10000);
    const active=!Object.keys(options).length;
    assert.equal(b.pc.closed,+!active,JSON.stringify(options));
    assert.equal(b.reads(),active?13:0);
    if(active){
      assert.equal(b.demo.ready,false);
      change(b,'connected');await b.advance(30000);
      assert.equal(b.demo.ready,true);
      assert.equal(b.signals.length,1);
      assert.equal(b.reads(),13);
    }
  }
});

test('a disabled track, bad candidate, non-idle state, or stalled sample keeps the original deadline',async()=>{
  for(const damage of [
    b=>{b.video.paused=true;}, b=>{b.tracks[0].muted=true;}, b=>{b.tracks[1].enabled=false;},
    b=>{b.video.srcObject={};},b=>{b.demo.provider=true;},b=>{b.demo.wakeState='checking';},
    b=>{b.demo.thinking=true;},b=>{b.demo.listening=false;}, b=>{b.ws.bufferedAmount=1;},
    b=>{b.ws.readyState=3;},b=>{b.visibility(true);},b=>{b.pc.iceConnectionState='disconnected';},
    b=>{b.pc.getStats=()=>new Promise(()=>{});},
    b=>{b.pc.getStats=()=>Promise.reject(Error('unknown'));},
    ...['audio','video','pair','t'].map(id=>b=>{
      const read=b.pc.getStats;
      b.pc.getStats=async()=>{const s=await read();s.delete(id);return s;};
    })
  ]){
    const b=await standby();
    change(b,'disconnected');await b.advance(5100);damage(b);
    change(b,'connecting');await b.advance(899);assert.equal(b.pc.closed,0);
    await b.advance(1);assert.equal(b.pc.closed,1,String(damage));
  }
});

test('input and role changes revoke a grant; repeated role changes cannot postpone a pending deadline',async()=>{
  for(const late of [false,true])for(const input of [false,true]){
    const b=await standby();
    asCharacter(b,'fixture-a');
    await vm.runInContext('startMic()',b.context);
    b.demo.listening=true;
    change(b,'disconnected');await b.advance(late?7000:5300);
    assert.equal(b.pc.closed,0);
    if(input)b.context.capture.active.volume(-20);
    else asCharacter(b,'fixture-b');
    if(!late){
      asCharacter(b,'fixture-a');
      change(b,'connecting');await b.advance(699);assert.equal(b.pc.closed,0);
      await b.advance(1);
    }
    assert.equal(b.pc.closed,1);
    await b.advance(1500);await b.ready();await b.advance(25000);
    assert.equal(b.signals.length,2);
    assert.equal(b.demo.pc.closed,0);
  }
});

test('a pending stat cannot grant time to another role on the same live peer',async()=>{
  const b=await standby();
  asCharacter(b,'fixture-a');
  const read=b.pc.getStats;
  let release;
  b.pc.getStats=()=>new Promise(ok=>{release=async()=>ok(await read());});
  change(b,'disconnected');await b.advance(5000);
  asCharacter(b,'fixture-b');await release();await defer();
  b.pc.getStats=read;
  await b.advance(1000);
  assert.equal(b.pc.closed,1);
  assert.equal(b.reads(),1);
});

test('fresh checks after a new role and a second outage still have an 11.5s absolute cap',async()=>{
  const b=await standby();
  change(b,'disconnected');await b.advance(8000);change(b,'connected');
  asCharacter(b,'fixture-b');
  change(b,'disconnected');await b.advance(11499);
  assert.equal(b.pc.closed,0);
  await b.advance(1);assert.equal(b.pc.closed,1);
  assert.equal(b.ws.closed,1);
});

test('loss after extension exits once, even if a late event or a second owner follows',async()=>{
  for(const kind of ['failed','stall','hang','audio','pair','display']){
    const b=await standby();
    change(b,'disconnected');await b.advance(6300);
    assert.equal(b.pc.closed,0);
    if(kind==='failed')b.pc.fail();
    if(kind==='stall')b.video.getVideoPlaybackQuality=()=>({totalVideoFrames:4,droppedVideoFrames:0});
    if(kind==='hang')b.pc.getStats=()=>new Promise(()=>{});
    if(kind==='audio')b.tracks[0].muted=true;
    if(kind==='pair')b.pc.iceConnectionState='failed';
    if(kind==='display')b.visibility(true);
    await b.advance(620);assert.equal(b.pc.closed,1,kind);
    await b.advance(1500);await b.ready();await b.advance(25000);
    assert.equal(b.signals.length,2);
    assert.equal(b.demo.pc.closed,0);
  }
});

test('retained RTP statistics IDs cannot conceal replacement of a media source or old report',async()=>{
  for(const key of ['audio','video'])for(const field of ['ssrc','timestamp']){
    for(const early of [false,true]){
      const b=await standby();
      const original=b.pc.getStats;
      let readings=0;
      b.pc.getStats=async()=>{
        const map=await original();
        const row=map.get(key);
        if(++readings>=(early?2:5))row[field]=field==='ssrc'?1234:0;
        return map;
      };
      change(b,'disconnected');
      await b.advance(early?5999:6300);assert.equal(b.pc.closed,0);
      await b.advance(early?1:620);assert.equal(b.pc.closed,1,key+':'+field);
    }
  }
});

test('ambiguous source identity, timestamps and invalid receiver counters keep the six-second bound',async()=>{
  for(const [key,value]of [['ssrc',null],['ssrc',-1],['ssrc',2**32],['ssrc','1'],['ssrc',NaN],
    ['timestamp',NaN],['timestamp',-100],['timestamp',Infinity],['timestamp',null],['timestamp','5000'],
    ['packetsReceived',-1],['framesDecoded',1.2]]){
    const b=await standby(),read=b.pc.getStats;
    b.pc.getStats=async()=>{
      const map=await read();
      map.get('video')[key]=value;
      return map;
    };
    change(b,'disconnected');await b.advance(6000);assert.equal(b.pc.closed,1);
  }
});

test('media grace cannot bridge a changed selection count on an unchanged ICE pair',async()=>{
  for(const early of [true,false])for(const [a,z]of [[1,3],[3,1],[2,undefined],[undefined,4],[1,1]]){
    const b=await standby(),original=b.pc.getStats;
    b.pc.getStats=async()=>{
      const map=await original();
      map.get('t').selectedCandidatePairChanges=b.reads()<(early?2:5)?a:z;
      return map;
    };
    change(b,'disconnected');
    await b.advance(early?5999:6300);assert.equal(b.pc.closed,0);
    await b.advance(early?1:620);assert.equal(b.pc.closed,Number(a!==z));
    if(a===z)change(b,'connected');
  }
});

test('invalid transport counters and conflicting pair bindings do not extend a deadline',async()=>{
  for(const damage of [
    ...[null,'2',true,-2,Infinity,1.5,NaN,Number.MAX_SAFE_INTEGER+1].map(value=>
      s=>s.get('t').selectedCandidatePairChanges=value),
    s=>s.get('pair').transportId='other',
    s=>{s.set('other',s.get('t'));s.delete('t');},
    s=>{s.set('previous',s.get('video'));s.delete('video');}
  ]){
    const b=await standby(),original=b.pc.getStats;
    b.pc.getStats=async()=>{const map=await original();damage(map);return map;};
    change(b,'disconnected');await b.advance(6000);assert.equal(b.pc.closed,1);
  }
});
