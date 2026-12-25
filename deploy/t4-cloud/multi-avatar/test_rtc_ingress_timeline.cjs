'use strict';
const {test}=require('node:test');
const {runInNewContext}=require('node:vm');
const assert=require('node:assert/strict');
const {installIngressTimeline}=require('./rtc_ingress_timeline.cjs');

function fixture(){
  let t=1500,tick,done=false,handler,delay=2;
  const video={readyState:4,getVideoPlaybackQuality:()=>({totalVideoFrames:120,droppedVideoFrames:2})};
  const doc={hidden:false,querySelector:()=>video,
    addEventListener:(event,h)=>handler=h,removeEventListener:(event,h)=>{if(handler===h)handler=null;}};
  const perf={timeOrigin:1730000000000,now:()=>t};
  const vi={id:'PRIVATE-SOURCE',kind:'video',type:'inbound-rtp',
    framesReceived:101,framesDecoded:99,framesDropped:2,keyFramesDecoded:3,
    packetsReceived:1210,packetsLost:-1,freezeCount:2,totalFreezesDuration:.2348};
  const au={id:'SECRET',kind:'audio',type:'inbound-rtp',packetsReceived:455,packetsLost:8};
  const report=new Map([['v',vi],['a',au],['other',{type:'candidate-pair',address:'SENSITIVE'}]]);
  const pc={connectionState:'connected',getStats:async()=>{
    const when=perf.timeOrigin+t-delay;
    vi.timestamp=when;au.timestamp=when;
    vi.lastPacketReceivedTimestamp=when-27;au.lastPacketReceivedTimestamp=when-7;
    t+=4;
    return report;
  }};
  const w={qwenDemo:{pc}};w.top=w;
  runInNewContext('('+installIngressTimeline.toString()+')()', {performance:perf,window:w,document:doc,
    setInterval:(f,ms)=>{assert.equal(ms,60);tick=f;return 77;},
    clearInterval:id=>{assert.equal(id,77);done=true;}});
  return {pc,w,vi,au,report,video,stop:w.finishIngress,tick,
    add(ms){t+=ms;},cache(ms){delay=ms;},visible(yes){doc.hidden=!yes;handler();},
    stopped(){return done&&!handler;}};
}
test('page offsets, packet age and signed loss are retained without source identifiers',async()=>{
  const r=fixture();
  await r.tick();
  const o=r.stop();
  assert.deepEqual(Array.from(o.rows[0]),[1,1,1500,1504,1498,1498,27,7,1210,455,101,99,2,3,-1,8,2,235,120,2,1]);
  assert.doesNotMatch(JSON.stringify(o),/PRIVATE|SECRET|SENSITIVE|1730000/);
  assert.ok(r.stopped());
});
test('no time is guessed for an old report or missing input counters',async()=>{
  const r=fixture();r.cache(1050);
  delete r.vi.framesDecoded;delete r.vi.packetsLost;r.video.paused=true;
  await r.tick();
  const row=r.stop().rows[0];assert.equal(row[4],null);assert.equal(row[11],null);
  assert.equal(row[14],null);assert.equal(row[20],0);
});
test('track changes, hidden pages and ambiguous streams interrupt the sequence',async()=>{
  const r=fixture();
  await r.tick();r.vi.id='NEW';await r.tick();
  r.visible(false);await r.tick();r.visible(true);await r.tick();
  r.report.set('extra',r.vi);await r.tick();r.report.delete('extra');await r.tick();
  const o=r.stop();
  assert.deepEqual(Array.from(o.rows,row=>row[1]),[1,2,3,4]);
  assert.deepEqual(Array.from(o.rows,row=>row[0]),[1,2,3,5]);
  assert.equal(o.hidden,1);assert.equal(o.missing,1);
});
test('replacing the peer or stopping during a read never adds stale rows',async()=>{
  const r=fixture();let release;
  r.pc.getStats=()=>new Promise(resolve=>{release=resolve;});
  const p=r.tick();await r.tick();
  r.w.qwenDemo.pc=null;release(r.report);await p;
  r.w.qwenDemo.pc=r.pc;
  const other=r.tick();const o=r.stop();release(r.report);await other;
  assert.equal(o.rows.length,0);assert.equal(o.pending,1);
  assert.equal(o.busy,1);assert.equal(o.changed,1);assert.ok(r.stopped());
});
test('a rejected read is counted and the upper bound is enforced',async()=>{
  const r=fixture(),read=r.pc.getStats;r.pc.getStats=()=>Promise.reject(Error('unavailable'));
  await r.tick();r.pc.getStats=read;
  for(let j=0;j<3073;j++)await r.tick();
  const o=r.stop();
  assert.equal(o.errors,1);assert.equal(o.rows.length,3072);assert.equal(o.overflow,1);
});
