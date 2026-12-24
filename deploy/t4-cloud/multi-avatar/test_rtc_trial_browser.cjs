'use strict';
const assert=require('node:assert/strict');
const test=require('node:test');
const {runTrial,instrument}=require('./rtc_trial_browser.cjs');
const release='abcd01234567';
const health={release_id:release,model:'qwen-audio-3.1-realtime-flash',avatar_id:'peizong',
  session_present:false,rtc_connected:false};

test('voice interruption never installs route fault injection, including legacy alias',async()=>{
  const {scenarioFor}=require('./rtc_trial_browser.cjs');
  for(const mode of ['barge','fallback','media_failure','direct','extended','standby']){
    const scripts=[];
    const goto=async()=>{};
    const page={goto,addInitScript:async(fn,arg)=>scripts.push({fn,arg})};
    await instrument(page,mode);
    const fault=['direct','fallback','media_failure'].includes(mode);
    assert.equal(scenarioFor(mode),fault?'basic':mode==='barge'?'direct':mode);
    assert.equal(page.goto!==goto,fault);
    assert.equal(scripts.length,fault?2:1);
    if(fault)assert.equal(scripts[1].arg,mode==='media_failure');
    const context={document:{addEventListener:(name,fn)=>fn(),querySelector:()=>({
      requestVideoFrameCallback:cb=>{context.tick=cb;}
    })}};
    context.window=context;
    require('node:vm').runInNewContext('('+scripts[0].fn.toString()+')(1)',context);
    context.tick(0,{presentedFrames:1});
    context.tick(1,{presentedFrames:2});
    assert.equal(context.trialFrames.length,1);
    assert.equal(context.trialFrameOverflow,1);
    assert.equal(scripts[0].arg,mode==='extended'?400000:mode==='standby'?40000:12000);
  }
});

test('reject any mixed model, non-test role, different release or active session',async()=>{
  for(const patch of [{model:'plus'},{avatar_id:'xiaolin'},{release_id:'other'},
                      {rtc_connected:true},{session_present:true},{render_error:'unavailable'}]){
    await assert.rejects(runTrial({health:{...health,...patch},release,mode:'weak'}),/Expected idle/);
  }
  await assert.rejects(runTrial({health,release,mode:'relay_unknown'}),/Unknown B3/);
});

test('only the approved plain TURN endpoint is redirected to the chosen loopback port',async()=>{
  const origin='turn:192.0.2.94:6478?transport=tcp';
  for(const [mode,port] of [['weak',19485],['tcp_probe',19486],['weak_probe',19487],['rate_only',19490],['stall_only',19491],['calibrated',19492],['calibrated_rate',19493]]){
    assert.equal(require('./rtc_trial_browser.cjs').scenarioFor(mode),'relay_tcp');
    const scripts=[];
    const page={goto:url=>url,addInitScript:(fn,arg)=>scripts.push([fn,arg])};
    await instrument(page,mode);
    const [init,arg]=scripts[0];
    const window={RTCPeerConnection:class {constructor(config){this.config=config;}}};
    require('node:vm').runInNewContext('('+init.toString()+')(arg)',{window,arg});
    const make=urls=>new window.RTCPeerConnection({iceServers:[{urls}]}).config;
    assert.throws(()=>make('turns:192.0.2.94:6478?transport=tcp'),/No matching/);
    assert.throws(()=>make('turn:other:6478?transport=tcp'),/No matching/);
    const config=make([origin,'stun:xyz']);
    assert.equal(config.iceTransportPolicy,'relay');
    assert.equal(config.iceServers[0].urls.join(','),'turn:127.0.0.1:'+port+'?transport=tcp');
    assert.equal(page.goto('/'),'/?rtc_route=tcp');
  }
});

test('failed pages can retain route evidence without retaining addresses',async()=>{
  const {selectedRoute}=require('./rtc_trial_browser.cjs');
  const report=new Map([
    ['a',{type:'transport',selectedCandidatePairId:'b'}],
    ['b',{localCandidateId:'c',remoteCandidateId:'d'}],
    ['c',{candidateType:'relay',protocol:'udp',relayProtocol:'tcp',port:12000,address:'host'}],
    ['d',{port:10347,address:'server'}]
  ]);
  const window={qwenDemo:{pc:{getStats:async()=>report}}};
  const page={evaluate:fn=>require('node:vm').runInNewContext('('+fn.toString()+')()',{window})};
  assert.deepEqual(JSON.parse(JSON.stringify(await selectedRoute(page))),
    {route:'relay',protocol:'udp',relay:'tcp',peerPort:10347,localRelayPort:12000});
  window.qwenDemo.pc.getStats=async()=>{window.qwenDemo.pc=null;return report;};
  assert.equal(await selectedRoute(page),null);
});

test('capture diagnostics even on a failed measurement and close the page',async()=>{
  const events=[];
  const browser={newPage:async()=>({
    goto:()=>{},addInitScript:()=>{},
    evaluate:async()=>({frames:[[1,2,3,4,5]]}),close:()=>events.push('closed')
  })};
  const run=async(wrapper,origin,scenario)=>{
    assert.equal(origin,'https://127.0.0.1:6445');
    assert.equal(scenario,'relay_tcp');
    const page=await wrapper.newPage({});
    try{throw Error('measurement failed');}finally{await page.close();}
  };
  await assert.rejects(runTrial({browser,release,health,mode:'weak',run,
    collect:data=>events.push(data.frames.length)}),/measurement failed/);
  assert.deepEqual(events,[1,'closed']);
});

test('failed wake keeps its original count and distinguishes late, silent and unobserved',async()=>{
  const {wakeVerdict,lateWake}=require('./rtc_trial_browser.cjs');
  const sample={countAtCheck:0,doneMs:800,checkedMs:1320};
  const play={type:'playing',at:30,audible:0,wakeSample:sample};
  const checks=[play,{type:'playback_done',at:830}];
  const stats=new Map([['rx',{type:'inbound-rtp',kind:'audio',packetsReceived:88}]]);
  const pc={getStats:async()=>stats};
  const window={checks,qwenDemo:{pc,mic:{context:{state:'running'}}}};
  const page={evaluate:fn=>require('node:vm').runInNewContext('('+fn.toString()+')()',
    {window,performance:{now:()=>1600},setTimeout:fn=>fn()})};
  const tail=await lateWake(page);
  assert.equal(wakeVerdict(sample,tail),'no_sound_observed');
  assert.equal(wakeVerdict(sample,tail.slice(0,-1)),'incomplete');
  tail.at(-1).audible=1;
  assert.equal(wakeVerdict(sample,tail),'one_sample');
  play.audible=2;
  assert.equal(wakeVerdict(sample,await lateWake(page)),'late');
  assert.equal(sample.countAtCheck,0);
  checks.push({type:'interrupted'});
  assert.equal((await lateWake(page)).length,0);
  assert.equal(wakeVerdict({...sample,countAtCheck:2}),'on_time');
  assert.equal(wakeVerdict({}),'unmeasured');
});

test('verify actual peer closure during a shadowed failure, never assume close succeeded',async()=>{
  class Peer extends EventTarget {
    get connectionState(){return this.state;}
    getConfiguration(){return {iceServers:[]};}
    getTransceivers(){return [];}
    async setLocalDescription(){}
    close(){if (!this.ignoreClose)this.state='closed';}
  }
  const scripts=[];
  const context={RTCPeerConnection:Peer,fetch(){},performance:{now:()=>151},DOMException};
  context.window=context;
  await instrument({goto:async()=>{},addInitScript:(fn,arg)=>scripts.push({fn,arg})},'media_failure');
  require('node:vm').runInNewContext('('+scripts[1].fn.toString()+')(true)',context);
  for(const ignore of [false,true]){
    const peer=new context.RTCPeerConnection();
    peer.ignoreClose=ignore;
    peer.state='connected';
    await peer.setLocalDescription({});
    Object.defineProperty(peer,'connectionState',{value:'failed',configurable:true});
    peer.close();
    assert.equal(peer.connectionState,'failed');
    delete peer.connectionState;
    assert.equal(peer.connectionState,ignore?'connected':'closed');
    assert.equal(context.trialEvents.at(-1).closedMs,ignore?undefined:151);
  }
});
