'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const {installClock}=require('./rtc_receiver_clock.cjs');

function record(values) {
  let now=10, tick, hidden, count=0;
  const document={hidden:false, addEventListener:(_,cb)=>hidden=cb, removeEventListener:()=>hidden=null};
  const window={qwenDemo:{pc:{getStats:async()=>new Map(values.map((v,i)=>[i,v]))}}};
  window.top=window;
  const context=vm.createContext({
    window, document,
    performance:{now:()=>now,timeOrigin:2000}, Date:{now:()=>2001+now},
    setInterval:(cb,ms)=>{assert.equal(ms,50);tick=cb;return ++count;},
    clearInterval:id=>{assert.equal(id,1);tick=null;},
  });
  const probe=vm.runInContext('('+installClock.toString()+')',context);
  probe();probe();
  return {window, count, hide(){document.hidden=true;hidden();}, advance(n,check=true){now+=n;if(check)tick();},
    done(){return !tick && !hidden;}};
}
const video={type:'inbound-rtp',kind:'video',framesDecoded:10,totalDecodeTime:.02,
             decoderImplementation:'D3D11 private',powerEfficientDecoder:true};
test('receiver anchors, filtering, end gap and cleanup',async()=>{
  const test=record([video]);
  assert.equal(test.count,1);
  test.advance(60);test.advance(150);test.advance(100,false);
  const row=JSON.parse(JSON.stringify(await test.window.receiverTiming()));
  assert.deepEqual(row,{origin:2000,begin:[2010,2011],end:[2320,2321],background:false,
    delays:[[70,220],[220,320]],overflow:0,decoder:'windows_hardware',efficient:true,meanDecodeUs:2000});
  assert.ok(test.done());
});
test('unknown, hidden and truncated diagnostics stay distinguishable',async()=>{
  const test=record([video,video]);test.hide();
  for(let n=0;n<503;n++)test.advance(101);
  const row=await test.window.receiverTiming();
  assert.equal(row.delays.length,500);
  assert.equal(row.background,true);
  assert.equal(row.overflow,3);
  assert.equal(row.decoder,'unknown');
  assert.equal(row.meanDecodeUs,null);
  assert.equal(row.efficient,null);
});
