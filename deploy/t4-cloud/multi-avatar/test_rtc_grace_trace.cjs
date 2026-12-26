'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const dir=path.resolve(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2');
const api=require(path.join(dir,'rtc_media_grace.js'));
const transport=fs.readFileSync(path.join(dir,'rtc_transport.js'),'utf8');
function input(i){
  return new Map([
    {id:'tx',type:'transport',dtlsState:'connected',selectedCandidatePairId:'pair',selectedCandidatePairChanges:1},
    {id:'pair',type:'candidate-pair',state:'succeeded',nominated:true,transportId:'tx',
     localCandidateId:'sensitive-local',remoteCandidateId:'sensitive-remote'},
    ...['audio','video'].map(kind=>({id:kind,kind,type:'inbound-rtp',transportId:'tx',
      ssrc:91234567,bytesReceived:200000*i,packetsReceived:20*i,framesDecoded:i*15,timestamp:88888888+400*i}))
  ].map(r=>[r.id,r]));
}
function fixture(change=()=>{},out=[]){
  const jobs=new Map(),expired=[];
  let id=0,reads=0,t=0;
  const clock={performance:{now:()=>t},clearTimeout:key=>jobs.delete(key),
    setTimeout:(f,ms)=>{jobs.set(++id,{f,time:t+ms});return id;}};
  const tracks=['audio','video'].map(kind=>({kind,readyState:'live',enabled:true,muted:false}));
  const stream={getTracks:()=>tracks},video={ownerDocument:{hidden:false},paused:false,ended:false,
    readyState:4,srcObject:stream,getVideoPlaybackQuality:()=>({totalVideoFrames:reads*14,droppedVideoFrames:0})};
  const ctx={idle:true,owner:{readyState:1},session:'sensitive-session',video,stream};
  const pc={connectionState:'connected',iceConnectionState:'completed',
    getReceivers:()=>tracks.map(track=>({track})),
    getStats:async()=>{
      const data=input(++reads);
      const task=change(reads,data);
      return task instanceof Promise?task:data;
    }};
  const control=vm.runInNewContext(transport+'\nAvatarTransport;',clock);
  const guard=api.watch(control,pc,()=>true,()=>expired.push(t),()=>{},()=>ctx,clock,out);
  const state=s=>{pc.connectionState=s;guard.observe();};
  state('connected');state('connecting');
  return {out,guard,expired,ctx,state,pc,tracks,
    async advance(until){
      for(;;){
        const next=[...jobs].sort((a,b)=>a[1].time-b[1].time)[0];
        if(!next||next[1].time>until)break;
        jobs.delete(next[0]);t=next[1].time;next[1].f();
        for(let i=0;i<6;i++)await Promise.resolve();
      }
      t=until;
    },
    finish(when){
      guard.close();guard.close();
      assert.deepEqual(expired,when);assert.equal(jobs.size,0);
      assert.doesNotMatch(JSON.stringify(out),/sensitive|91234567|88888888/);
    }};
}
test('healthy idle extension records only relative progress and stops cleanly',async()=>{
  const f=fixture();await f.advance(10000);f.state('connected');await f.advance(20000);f.finish([]);
  const logs=f.out.filter(l=>l.event==='read');
  assert.equal(logs.length,13);
  assert.equal(logs[0].at,4950);
  assert.equal(logs[0].delta,undefined);
  assert.deepEqual(logs[1].delta,[200000,20,200000,20,15,14,400,400]);
  assert.deepEqual(f.out.filter(l=>l.event!=='read').map(l=>l.event),['start','extended','restored']);
});
test('fixed reasons distinguish candidate state, late and missing media progress',async()=>{
  for(const [reason,alter]of [
    ['checking',s=>s.get('pair').state='in-progress'],['not_nominated',s=>s.get('pair').nominated=false],
    ['selection',s=>s.get('tx').selectedCandidatePairChanges=3],['audio_source',s=>s.get('audio').ssrc++],
    ['video_clock',s=>s.get('video').timestamp=0],['decode',s=>s.get('video').framesDecoded=60],
    ['audio_packets',s=>s.get('audio').packetsReceived=80],['transport',s=>s.get('tx').dtlsState='checking'],
    ['pair',s=>s.get('pair').state='sensitive-state'],['stats_error',()=>{throw Error('sensitive-source');}]
  ]){
    const f=fixture((n,s)=>{if(n===5)alter(s);});
    await f.advance(12000);f.finish([6550]);
    assert.deepEqual(f.out.filter(l=>l.event==='reject').map(l=>l.reason),[reason]);
    assert.equal(f.out.at(-1).event,'expire');
  }
});
test('early rejection does not alter the 6s timer, late hung read gets 180ms',async()=>{
  for(const [nth,when]of [[2,6000],[5,6730]]){
    const f=fixture(n=>n===nth?new Promise(()=>{}):undefined);
    await f.advance(12000);f.finish([when]);
    const failure=f.out.find(l=>l.event==='reject');
    assert.equal(failure.reason,'read_timeout');assert.equal(failure.cost,180);
  }
});
test('context changes, input and media stalls remain distinct',async()=>{
  for(const [reason,change]of [['track',f=>f.tracks[1].muted=true],['context',f=>f.ctx.idle=false],
    ['input',f=>f.guard.input()],['video',f=>f.ctx.video.paused=true],['owner',f=>f.guard.changeOwner()],
    ['ice',f=>f.pc.iceConnectionState='checking']]){
    const f=fixture();await f.advance(6200);change(f);await f.advance(12000);
    f.finish([['input','owner'].includes(reason)?6200:6550]);
    assert.equal(f.out.find(l=>l.event==='reject').reason,reason);
  }
});
test('tracing cannot delay the cap or cause a second timeout',async()=>{
  for(const out of [Object.freeze([]),new Array(64).fill(0),null,[],{push:()=>{throw Error();}}]){
    const f=fixture(undefined,out);await f.advance(12400);f.finish([11500]);
    if(Array.isArray(out))assert.ok(out.length<=64);
  }
});
