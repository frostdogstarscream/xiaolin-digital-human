'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {frameStats,bindReceiver,routeAttempt,mediaRoute,observeBuffer}=require('./rtc_transport.js');

test('TCP hints respect measured queueing, idle pairs and route changes',()=>{
  for(const mode of ['','fixed','hold']){
    const pc={},tracks=['audio','video'].map(kind=>({track:{kind},jitterBufferTarget:null}));
    for(const r of tracks)bindReceiver(pc,r,60,true,mode);
    function step(id,a,v,quiet=true){
      const row={route_id:id,rtt_ms:250,window_ms:1000,framesDecoded:50,
        audio_buffer_ms:a,video_buffer_ms:v,freezeCount:1};
      observeBuffer(pc,row,quiet,true);
      assert.deepEqual(tracks.map(r=>r.jitterBufferTarget),[row.playout_target_ms,row.playout_target_ms]);
      return row;
    }
    assert.equal(step(3,160,35).playout_target_ms,mode?60:90);
    assert.equal(step(3,110,151).playout_held,mode==='hold'?1:undefined);
    assert.equal(step(3,30,30,false).playout_target_ms,mode?60:120);
    assert.equal(step(3,30,30).playout_target_ms,mode==='fixed'?60:120);
    assert.equal(step(2,200,200).playout_target_ms,120);
    assert.equal(step(3,200,200,false).playout_target_ms,120);
  }
});

function queuedPair(mode='align'){
  const pc={},tracks=['audio','video'].map(kind=>({track:{kind},jitterBufferTarget:null}));
  for(const r of tracks)bindReceiver(pc,r,60,true,mode);
  function sample(extra={},idle=true){
    const row={route_id:3,rtt_ms:226,window_ms:1000,framesDecoded:50,
      audio_buffer_ms:507,video_buffer_ms:209,...extra};
    observeBuffer(pc,row,idle,true);
    return row;
  }
  return {tracks,sample};
}

test('queued audio trial requires sustained high TCP RTT and two measured streams',()=>{
  for(const extra of [{route_id:1},{route_id:2},{rtt_ms:179},{audio_buffer_ms:319},
    {audio_buffer_ms:340,video_buffer_ms:241},{video_buffer_ms:261},{audio_buffer_ms:Infinity},
    {audio_buffer_ms:undefined},{video_buffer_ms:-1},{video_buffer_ms:NaN}]){
    const {sample}=queuedPair();
    sample(extra);
    assert.equal(sample(extra).playout_eligible,0);
    assert.notEqual(sample(extra).playout_target_ms,240);
  }
  for(const mode of ['','hold','fixed']){
    const {sample}=queuedPair(mode);
    sample();
    assert.equal(sample().playout_align,undefined);
    assert.notEqual(sample().playout_target_ms,240);
  }
});

test('paired hint uses idle only and releases on a route change or sustained relief',()=>{
  const {sample,tracks}=queuedPair();
  assert.equal(sample().playout_target_ms,60);
  assert.equal(sample({window_ms:3000}).playout_target_ms,undefined);
  assert.equal(sample().playout_eligible,0);
  assert.equal(sample({},false).playout_target_ms,60);
  assert.equal(sample().playout_target_ms,240);
  assert.deepEqual(tracks.map(t=>t.jitterBufferTarget),[240,240]);
  assert.equal(sample({route_id:2},false).playout_target_ms,240);
  assert.equal(sample({route_id:2}).playout_target_ms,60);
  assert.equal(sample().playout_eligible,0);
  assert.equal(sample().playout_target_ms,240);
  const relief={audio_buffer_ms:100,rtt_ms:40};
  assert.equal(sample(relief).playout_target_ms,240);
  assert.equal(sample(relief).playout_target_ms,60);
  assert.deepEqual(tracks.map(t=>t.jitterBufferTarget),[60,60]);
});

test('failed paired hint rolls back, external receiver override wins',()=>{
  for(const manual of [false,true]){
    const {sample,tracks}=queuedPair();
    sample();
    if(manual)tracks[0].jitterBufferTarget=80;
    else Object.defineProperty(tracks[1],'jitterBufferTarget',{get(){return 60},set(v){if(v===240)throw Error('refused')}});
    assert.equal(sample().playout_target_ms,undefined);
    assert.equal(sample().playout_align,undefined);
    assert.deepEqual(tracks.map(t=>t.jitterBufferTarget),[manual?80:60,60]);
  }
});

test('sustained jitter raises both targets only at idle and restores after six quiet windows',()=>{
  const pc={}, tracks=['audio','video'].map(kind=>({track:{kind},jitterBufferTarget:null}));
  for(const r of tracks)bindReceiver(pc,r,60,true);
  const observe=(rtt_ms,quiet=true)=>{
    const row={rtt_ms,window_ms:1000,framesDecoded:50};
    observeBuffer(pc,row,quiet);
    return row.playout_target_ms;
  };
  assert.equal(observe(200),60);
  assert.equal(observe(220,false),60);
  assert.equal(observe(240),120);
  assert.deepEqual(tracks.map(r=>r.jitterBufferTarget),[120,120]);
  for(let i=0;i<5;i++)assert.equal(observe(20),120);
  assert.equal(observe(20,false),120);
  assert.equal(observe(20),60);
  tracks[0].jitterBufferTarget=90;
  observe(220);
  assert.equal(observe(250),undefined);
  assert.deepEqual(tracks.map(r=>r.jitterBufferTarget),[90,60]);
});

test('unflagged and unrelated peers ignore playout changes, failed pair restores prior targets',()=>{
  for(const enabled of [true,false]){
    const pc={},audio={track:{kind:'audio'},jitterBufferTarget:null};
    const video={track:{kind:'video'},get jitterBufferTarget(){return 60;},
      set jitterBufferTarget(x){if(x!==60)throw Error('rejected');}};
    for(const r of [audio,video])bindReceiver(pc,r,60,enabled);
    const row={freezeCount:1,framesDecoded:30,window_ms:1000};
    observeBuffer(pc,row,true);
    assert.equal(row.playout_target_ms,enabled?60:undefined);
    observeBuffer({},row,true);
    observeBuffer(pc,row,true);
    assert.equal(audio.jitterBufferTarget,60);
    assert.equal(video.jitterBufferTarget,60);
  }
});

test('isolated media failure tries UDP relay once and preserves TLS fallback',()=>{
  const config={bundlePolicy:'max-bundle',iceServers:[
    {urls:'turn:example.test?transport=tcp'},{urls:'turns:example.test?transport=tcp'}]};
  const first=mediaRoute(config,1,null,false,true);
  assert.equal(first.iceTransportPolicy,'relay');
  assert.equal(first.bundlePolicy,undefined);
  assert.deepEqual(first.iceServers,[{urls:['turn:example.test?transport=udp']}]);
  assert.deepEqual(mediaRoute(config,2,null,false,true),mediaRoute(config,2,null,false));
  const tls={iceServers:config.iceServers.slice(1)};
  assert.deepEqual(mediaRoute(tls,1,null,false,true).iceServers,tls.iceServers);
  assert.deepEqual(mediaRoute(config,1,'udp',false,true).iceServers,config.iceServers);
});

test('only the first isolated control reconnect can reselect a direct route',()=>{
  const config={iceServers:[{urls:'turns:example.test'}],bundlePolicy:'max-bundle'};
  for(const [i,flag,control,route,expected] of [
    [1,true,true,null,0],[2,true,true,null,2],[1,undefined,true,null,1],
    [1,true,false,null,1],[1,true,true,'udp',1],[0,true,false,null,0]]){
    const attempt=routeAttempt(i,flag,control,route);
    assert.equal(attempt,expected);
    const policy=mediaRoute(config,attempt,route,false);
    assert.equal(policy.iceTransportPolicy,expected?'relay':'all');
    assert.deepEqual(policy.iceServers,config.iceServers);
  }
});

test('receiver timing is paired per peer and rolls back on partial support',()=>{
  const track=kind=>({track:{kind},jitterBufferTarget:null});
  const audio=track('audio'),video=track('video'),pc={};
  bindReceiver(pc,audio,60);
  bindReceiver({},video,60);
  assert.equal(audio.jitterBufferTarget,null);
  bindReceiver(pc,video,60);
  assert.deepEqual([audio.jitterBufferTarget,video.jitterBufferTarget],[60,60]);
  const bad=track('video');
  Object.defineProperty(bad,'jitterBufferTarget',{set(){throw Error('unsupported');}});
  bindReceiver(pc,bad,90);
  assert.equal(audio.jitterBufferTarget,60);
  bindReceiver(pc,video,1);
  assert.equal(video.jitterBufferTarget,60);
});

test('callback skips do not count as lost frames and timing resets by peer',()=>{
  const frames=frameStats();
  const tick=(n,t,r)=>frames.observe({presentedFrames:n,presentationTime:t,receiveTime:r,processingDuration:.004});
  tick(10,80,20);tick(13,140,85);
  assert.deepEqual(frames.read(),{callback_skips:2,present_gap_ms:60,receive_gap_ms:65,decode_peak_ms:4});
  tick(14,160,95);
  assert.equal(frames.read().callback_skips,0);
  const next=frameStats();
  next.observe({presentedFrames:33});
  assert.equal(next.read().present_gap_ms,0);
});

const {routeController,recoveryPlan}=require('./rtc_transport.js');
const ice={iceServers:[{urls:'stun:server'}, {urls:['turn:server?transport=tcp',
  'turn:server?transport=udp','turns:server'],username:'test'}]};

test('B3 separates direct, UDP relay and TCP/TLS without mutating the config',()=>{
  const routes=routeController();
  assert.deepEqual(routes.choose(ice,0,false).iceServers,[{urls:['stun:server']}]);
  assert.equal(routes.choose(ice,1,true).iceTransportPolicy,'all');
  const udp=routes.choose(ice,2,false);
  assert.equal(udp.iceTransportPolicy,'relay');
  assert.deepEqual(udp.iceServers,[{username:'test',urls:['turn:server?transport=udp']}]);
  assert.deepEqual(routes.choose(ice,3,false).iceServers[0].urls,['turn:server?transport=tcp','turns:server']);
  assert.equal(ice.iceServers[1].urls.length,3);
  assert.equal(routes.choose(ice,1,true,'tcp').iceTransportPolicy,'relay');
  assert.equal(routes.tier,2);
  const tls={iceServers:[{urls:'turns:server'}]};
  assert.throws(()=>routes.choose(tls,0,false,'udp'));
  assert.deepEqual(routes.choose(tls,1,false).iceServers,[{urls:['turns:server']}]);
});

test('only two standby probe successes can promote a current unpinned peer',async()=>{
  const r=routeController(),pc={},other={};
  r.choose(ice,1,false);r.attach(pc,0);
  let switches=0,probes=0;
  const check=(now,ready=true,result=true)=>r.check(pc,now,()=>ready,
    async()=>{probes++;return result;},()=>switches++);
  await check(1000);await check(30000,false);assert.equal(probes,0);
  await check(30000);await check(60000,true,false);await check(90000);
  assert.equal(switches,0);
  await check(120000);await check(150000);assert.equal(switches,1);
  assert.equal(probes,4);
  await r.check(pc,250000,()=>true,async()=>{r.attach(other,0);return true;},()=>switches++);
  await r.check(other,300000,()=>true,async()=>true,()=>switches++);
  assert.equal(switches,1);
  r.choose(ice,0,false,'tcp');r.attach(pc,0);
  await check(400000);await check(500000);assert.equal(switches,1);
});

test('a TCP standby needs two votes for the same route, then one relay retry',async()=>{
  const r=routeController(),pc={},picked=[];
  r.choose(ice,0,false);r.choose(ice,1,false);r.choose(ice,2,false);r.attach(pc,0);
  const poll=(now,direct,relay)=>r.check(pc,now,()=>true,async()=>direct,
    tier=>picked.push(tier),async()=>relay);
  await poll(30000,true,false);await poll(60000,false,true);
  assert.deepEqual(picked,[]);
  await poll(125000,false,true); // stale observation cannot count
  assert.deepEqual(picked,[]);
  await poll(156000,false,true);
  assert.deepEqual(picked,[1]);
  const policy=r.choose(ice,1,true,null,true);
  assert.equal(r.tier,1);
  assert.deepEqual(policy.iceServers[0].urls,['turn:server?transport=udp']);
  r.choose(ice,2,false);assert.equal(r.tier,2);
  r.attach(pc,160000);
  await poll(195000,false,true);await poll(250000,false,true);
  assert.deepEqual(picked,[1]); // switch cooldown
  await poll(281000,true,true);await poll(312000,true,true);
  assert.deepEqual(picked,[1,0]);
  r.choose(ice,1,true);assert.equal(r.tier,0);
});

test('no TCP promotion on a stale peer, interrupted probe, user pin or failed allocation',async()=>{
  const r=routeController(),pc={},other={};
  r.choose(ice,1,false);r.choose(ice,2,false);r.attach(pc,0);
  let ready=true,called=0,upgrades=0;
  const poll=(time,relay)=>r.check(pc,time,()=>ready,async()=>false,
      ()=>upgrades++,async()=>{called++;return relay();});
  await poll(30000,()=>true);
  await poll(61000,()=>{ready=false;return true;});
  ready=true;await poll(93000,()=>true);await poll(125000,()=>false);
  await poll(156000,()=>{r.attach(other,156000);return true;});
  assert.equal(called,5);assert.equal(upgrades,0);
  r.choose(ice,0,false,'tcp');r.attach(pc,180000);
  await poll(220000,()=>true);assert.equal(called,5);
  r.choose(ice,1,true,'direct',true);assert.equal(r.tier,0);
  r.choose(ice,1,false);r.attach(pc,230000);await poll(270000,()=>true);
  assert.equal(called,5);assert.equal(upgrades,0);
});

test('probe uses explicit UDP URLs, closes every peer, never accepts TCP relay candidates',async t=>{
  const {probeUdpRelay}=require('./rtc_transport.js');
  let closed=0,config,type;
  const original=global.RTCPeerConnection;
  t.after(()=>{if(original)global.RTCPeerConnection=original;else delete global.RTCPeerConnection;});
  global.RTCPeerConnection=class {
    constructor(policy){config=policy;}
    addTransceiver(kind,opt){assert.equal(kind,'audio');assert.equal(opt.direction,'recvonly');}
    async createOffer(){if(type==='error')throw Error('failed');return {};}
    async setLocalDescription(){
      this.onicecandidate({candidate:{type:'relay',protocol:'udp',relayProtocol:type}});
      this.onicecandidate({candidate:null});
    }
    close(){closed++;}
  };
  for(type of ['tcp','udp','error']){
    assert.equal(await probeUdpRelay(ice),type==='udp');
    assert.equal(config.iceTransportPolicy,'relay');assert.equal(config.iceCandidatePoolSize,0);
    assert.deepEqual(config.iceServers,[{username:'test',urls:['turn:server?transport=udp']}]);
  }
  assert.equal(await probeUdpRelay({iceServers:[{urls:['turn:a','turns:a','turn:a?transport=tcp']}]}),false);
  assert.equal(closed,3);
});

test('B3 steps to 90ms only in silence, rebind and reconnect respect active speech',()=>{
  const pc={};
  for(const kind of ['audio','video'])bindReceiver(pc,{track:{kind},jitterBufferTarget:0},60,true);
  const sample=()=>({window_ms:1000,framesDecoded:48,freezeCount:1});
  let row=sample();observeBuffer(pc,row,true,true);assert.equal(row.playout_target_ms,90);
  row=sample();observeBuffer(pc,row,false,true);assert.equal(row.playout_target_ms,90);
  row=sample();observeBuffer(pc,row,true,true);assert.equal(row.playout_target_ms,120);
  const plan=recoveryPlan(true);
  const tick=(i,idle)=>{
    const m={window_ms:1000,framesDecoded:0};
    plan.observe(m,1000*i,idle);return m;
  };
  for(let i=1;i<=4;i++)assert.equal(tick(i,false).recover_stream,undefined);
  assert.equal(tick(5,true).recover_stream,1);
  assert.equal(tick(6,true).reconnect_idle,undefined);
  assert.equal(tick(7,true).reconnect_idle,1);
});

test('standby release requires the old socket to confirm a clean, specific teardown',()=>{
  const {requestStandbyRelease}=require('./rtc_transport.js');
  for(const [code,wasClean,allowed] of [[4012,true,true],[4012,false,false],[1000,true,false],[4001,true,false]]) {
    const sent=[];
    let count=0;
    const ws={readyState:1,send(s){sent.push(JSON.parse(s));},close(){}};
    const cancel=requestStandbyRelease(ws,()=>count++);
    assert.deepEqual(sent,[{type:'release_standby'}]);
    const close=ws.onclose;
    close({code,wasClean});close({code:4012,wasClean:true});cancel();
    assert.equal(count,Number(allowed));
    assert.equal(ws.onclose,null);
  }
});

test('manual, late and failed standby retirement cannot trigger an accelerated retry',()=>{
  const {requestStandbyRelease}=require('./rtc_transport.js');
  for(const fault of ['cancel','throw','not open']){
    let closed=0;
    const ws={readyState:fault==='not open'?3:1,send(){if(fault==='throw')throw Error();},close(){closed++;}};
    const cancel=requestStandbyRelease(ws,()=>assert.fail('Unverified cleanup'));
    const delayed=ws.onclose;
    cancel();cancel();
    if(delayed)delayed({code:4012,wasClean:true});
    assert.equal(closed,1);
  }
});

test('confirmed teardown bypasses only planned idle reconnects and never crosses attempts',()=>{
  const fs=require('node:fs'),vm=require('node:vm');
  const demoSource=fs.readFileSync(require('node:path').join(__dirname,'demo.js'),'utf8');
  const handler=demoSource.slice(demoSource.indexOf('let cancelStandbyRelease='),demoSource.indexOf('function state(value)'));
  const transport=require('./rtc_transport.js');
  function setup(overrides={}, quota=false){
    const timers=new Map();
    let count=0,requests=0,key=0;
    const ws={readyState:1,close(){},send(){requests++;}};
    const demo={ws,pc:{connectionState:'connected',close(){}},wakeState:'waiting',
      events:[],rows:new Map(),voiceRows:[],ready:true,provider:false,...overrides};
    const ctx={demo,clearWorkbench(){},captionTrack:null,subtitleNodes:null,latency:{history:[],reset(){}},
      retryQuota:quota,AvatarTransport:transport,leaving:false,reconnectTimer:null,
      reconnectAttempts:0,connectDeadline:0,disconnectTimer:0,handshakeTimer:0,document:{hidden:false},
      stopCaption(){},stopMic(){},controlConnect(){count++;},connectionNotice(){},error(){},
      stage:{classList:{remove(){}}},$(){return {classList:{remove(){},add(){}}};},
      clearTimeout(id){timers.delete(id);},setTimeout(fn,ms){timers.set(++key,{fn,ms});return key;}};
    vm.runInNewContext(handler,ctx);
    ctx.reconnectMedia('planned',true,true,true);
    return {ws,ctx,state:()=>[count,requests,timers.size],timer:()=>[...timers.values()][0]};
  }
  let cleared=0;
  const held={wakeDelivery:{clear(){cleared++;}}};
  const active=setup({latency:held});
  assert.equal(cleared,1);
  assert.equal(held.wakeDelivery,null);
  active.ctx.releaseMedia();
  assert.equal(cleared,1);
  const a=setup(),ack=a.ws.onclose,timeout=a.timer();
  assert.equal(timeout.ms,1500);
  assert.deepEqual(a.state(),[0,1,1]);
  ack({code:4012,wasClean:true});
  timeout.fn();
  assert.deepEqual(a.state(),[1,1,0]);
  const b=setup(),late=b.ws.onclose;
  b.timer().fn();late({code:4012,wasClean:true});
  assert.deepEqual(b.state(),[1,1,0]);
  const c=setup(),stale=c.ws.onclose;
  c.ctx.leaving=true;c.ctx.releaseMedia();
  stale({code:4012,wasClean:true});
  assert.equal(c.state()[0],0);
  const d=setup();
  d.ws.onclose({code:1000,wasClean:true});
  assert.deepEqual(d.state(),[0,1,1]);
  d.timer().fn();
  assert.deepEqual(d.state(),[1,1,0]);
  const e=setup({},true);
  assert.equal(e.timer().ms,4000);
  assert.deepEqual(e.state(),[0,0,1]);
  for(const active of [{userSpeaking:true},{speaking:true},{thinking:true},{provider:true},
       {wakeState:'checking'},{mic:{},micDb:-25}]){
    assert.deepEqual(setup(active).state(),[0,0,1]);
  }
});

test('a missing clock cannot raise the playout hint or carry congestion through the gap',()=>{
  const pc={},tracks=['audio','video'].map(kind=>({track:{kind},jitterBufferTarget:null}));
  for(const receiver of tracks)bindReceiver(pc,receiver,60,true);
  const tick=window_ms=>{
    observeBuffer(pc,{window_ms,framesDecoded:48,freezeCount:1},true,true);
    return tracks.map(r=>r.jitterBufferTarget);
  };
  assert.deepEqual(tick(NaN),[60,60]);
  assert.deepEqual(tick(1000),[90,90]);
  assert.deepEqual(tick(undefined),[90,90]);
  assert.deepEqual(tick(1000),[90,90]);
  assert.deepEqual(tick(1000),[120,120]);
});
