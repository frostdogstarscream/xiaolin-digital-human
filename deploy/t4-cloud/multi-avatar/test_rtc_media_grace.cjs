'use strict';
const assert=require('node:assert/strict');
const {test}=require('node:test');
const path=require('node:path');
const vm=require('node:vm');
const fs=require('node:fs');
const grace=require('./rtc_media_grace.cjs');
const source=fs.readFileSync(path.resolve(__dirname,
  '../../../avatar-2d/experiments/qwen-realtime-v2/rtc_transport.js'),'utf8');
function input(n){
  return new Map([
    {id:'t',type:'transport',dtlsState:'connected',selectedCandidatePairId:'pair'},
    {id:'pair',type:'candidate-pair',nominated:true,state:'succeeded',localCandidateId:'l',remoteCandidateId:'r'},
    ...['audio','video'].map(kind=>({id:kind,kind,transportId:'t',type:'inbound-rtp',
      bytesReceived:n*50,packetsReceived:n,framesDecoded:n}))
  ].map(r=>[r.id,r]));
}
function fixture(){
  let id=0;
  const jobs=new Map(), ctx={t:0,closed:[],stable:0,reads:0,valid:true};
  const clock={
    performance:{now:()=>ctx.t},
    clearTimeout:k=>jobs.delete(k),
    setTimeout(f,ms){jobs.set(++id,{f,t:ms+ctx.t});return id;}
  };
  const api=vm.runInNewContext(source+'\nAvatarTransport;',clock);
  const tracks=['audio','video'].map(kind=>({kind,readyState:'live',enabled:true,muted:false}));
  const stream={getTracks:()=>tracks};
  const pc=ctx.pc={
    connectionState:'connected',iceConnectionState:'completed',
    getReceivers:()=>tracks.map(track=>({track})),
    getStats(){ctx.reads++;return ctx.read?.(ctx.reads)??input(ctx.reads);}
  };
  const video=ctx.video={srcObject:stream,ownerDocument:{hidden:false},paused:false,ended:false,readyState:4,
    getVideoPlaybackQuality:()=>({totalVideoFrames:ctx.reads,droppedVideoFrames:0})};
  ctx.details={video,stream,owner:{readyState:1},session:'fiction',idle:true};
  ctx.watch=grace.watch(api,pc,()=>ctx.valid,()=>ctx.closed.push(ctx.t),()=>ctx.stable++,()=>ctx.details,clock);
  ctx.state=s=>{pc.connectionState=s;ctx.watch.observe();};
  ctx.advance=async end=>{
    while(true){
      const pick=[...jobs].sort((a,b)=>a[1].t-b[1].t)[0];
      if(!pick||pick[1].t>end)break;
      jobs.delete(pick[0]);ctx.t=pick[1].t;pick[1].f();await Promise.resolve();await Promise.resolve();
    }
    ctx.t=end;
  };
  ctx.interrupt=async()=>{
    ctx.state('connected');ctx.state('disconnected');
    await ctx.advance(1800);
    ctx.state('connecting');
  };
  ctx.check=expected=>{
    assert.deepEqual(ctx.closed,expected);
    ctx.watch.close();ctx.watch.close();
    assert.equal(jobs.size,0);
  };
  return ctx;
}

test('no new reads during healthy operation or a short outage',async()=>{
  const r=fixture();await r.interrupt();
  await r.advance(4000);r.state('connected');
  await r.advance(23999);assert.equal(r.stable,0);
  await r.advance(24000);assert.equal(r.stable,1);
  assert.equal(r.reads,0);r.check([]);
});
test('initial disconnection still expires at six seconds',async()=>{
  const r=fixture();r.state('disconnected');await r.advance(7000);
  assert.equal(r.reads,0);r.check([6000]);
});
test('progress across both tracks permits 10s recovery and fresh stability timer',async()=>{
  const r=fixture();await r.interrupt();
  await r.advance(10000);
  assert.equal(r.reads,13);
  r.state('connected');await r.advance(29999);assert.equal(r.stable,0);
  await r.advance(30000);assert.equal(r.stable,1);r.check([]);
});
test('long outage cannot keep renewing itself on repeated transitions',async()=>{
  const r=fixture();await r.interrupt();
  for(let i=2500;i<17000;i+=250){await r.advance(i);r.state(i%500?'connecting':'disconnected');}
  assert.ok(r.reads<=17);
  r.check([11500]);
});
test('loss of either track or rendering never buys time',async()=>{
  for(const damage of [
    s=>s.get('video').framesDecoded=1, s=>s.get('audio').packetsReceived=1,
    s=>s.get('audio').bytesReceived=1, s=>s.get('pair').state='failed',
    s=>s.get('pair').nominated=false, s=>s.get('video').transportId='old',
    s=>s.get('t').dtlsState='connecting', s=>s.delete('audio'),
    s=>s.set('other',{...s.get('audio'),id:'other'}),
    s=>s.get('audio').packetsReceived=NaN, (s,r)=>s.get('pair').localCandidateId='m'+r.reads,
    (s,r)=>r.video.getVideoPlaybackQuality=()=>({totalVideoFrames:10,droppedVideoFrames:0}),
    (s,r)=>r.pc.getReceivers=()=>[],
  ]){
    const r=fixture();
    r.read=n=>{const s=input(n);damage(s,r);return s;};
    await r.interrupt();await r.advance(11500);r.check([6000]);
  }
});
test('stale, hung, rejected and throwing reads cannot hold a failed peer',async()=>{
  for(const f of [()=>{throw Error('stats');},()=>Promise.reject(Error('stats')),
                  ()=>new Promise(()=>{}),()=>({})]){
    const r=fixture();r.read=f;
    await r.interrupt();await r.advance(12000);
    assert.equal(r.reads,1);r.check([6000]);
  }
});
test('late network loss exits at the next reading, even when stats hang',async()=>{
  for(const lost of [false,true]){
    const r=fixture();await r.interrupt();await r.advance(6300);
    assert.equal(r.closed.length,0);
    r.read=()=>lost?new Promise(()=>{}):input(2);
    await r.advance(11600);r.check([lost?6730:6550]);
  }
});
test('ending standby, changing session, owner or stream invalidates evidence',async()=>{
  for(const change of [
    r=>r.details.idle=false,r=>r.details.session='other',r=>r.video.paused=true,
    r=>r.details.owner={readyState:1},r=>r.video.srcObject=null,
    r=>r.pc.iceConnectionState='disconnected',r=>r.video.ownerDocument.hidden=true,
    r=>r.details.stream.getTracks()[0].muted=true,r=>r.details.owner.readyState=3,
    r=>r.video.readyState=0
  ]){
    const r=fixture();await r.interrupt();await r.advance(6001);change(r);
    await r.advance(11000);r.check([6150]);
  }
});
test('stale peer and late promise cannot resurrect timers or stop a new connection',async()=>{
  for(const action of ['retire','close','recover']){
    const r=fixture();
    let settle;
    r.read=n=>n===4?new Promise(resolve=>settle=resolve):input(n);
    await r.interrupt();await r.advance(6190);
    if(action==='retire')r.valid=false;
    if(action==='close')r.watch.close();
    if(action==='recover')r.state('connected');
    settle(input(4));await Promise.resolve();
    await r.advance(12600);
    assert.equal(r.reads,4);r.check([]);
  }
});
test('second outage uses a new original countdown and retains hard cap',async()=>{
  const r=fixture();await r.interrupt();await r.advance(8500);
  r.state('connected');await r.advance(10000);r.state('disconnected');
  r.read=()=>input(1);
  await r.advance(30000);r.check([16000]);
});
