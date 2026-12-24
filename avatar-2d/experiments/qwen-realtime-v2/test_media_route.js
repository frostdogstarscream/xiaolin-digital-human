const assert=require('node:assert/strict');
const test=require('node:test');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const src=fs.readFileSync(path.join(__dirname,'rtc_transport.js'),'utf8');
const fragment=src.slice(src.indexOf('function mediaRoute('),src.indexOf('function recoveryPlan('));
const {mediaRoute}=vm.runInNewContext(fragment+';({mediaRoute})');
function iceTrial(kinds,retry=false){
  const events=new Map(),timers=new Map();
  const wait=vm.runInNewContext(fragment+';waitForCandidates',{
    setTimeout(fn,ms){timers.set(ms,()=>{timers.delete(ms);fn();});return ms;},clearTimeout(ms){timers.delete(ms);}
  });
  const pc={addEventListener:(k,fn)=>events.set(k,fn),removeEventListener:k=>events.delete(k),
    localDescription:{sdp:kinds.map(k=>'a=candidate:1 1 udp 1 192.0.2.1 123 typ '+k+'\r\n').join('')}};
  return {timers,events,pc,done:wait(pc,retry)};
}
test('fast gather requires both UDP routes and cleans up on completion',async()=>{
  const fast=iceTrial(['srflx','relay']);
  fast.timers.get(200)();await fast.done;
  assert.equal(fast.timers.size+fast.events.size,0);
  for(const kind of ['host','srflx','relay']){
    const slow=iceTrial([kind]);
    slow.timers.get(200)();
    assert.ok(slow.timers.has(8000));
    slow.events.get('icecandidate')({candidate:null});
    await slow.done;
    assert.equal(slow.events.size,0);
  }
});
test('retry keeps the full timeout, an empty offer fails',async()=>{
  const retry=iceTrial(['srflx','relay'],true);
  assert.deepEqual([...retry.timers.keys()],[12000]);
  retry.timers.get(12000)();await retry.done;
  const empty=iceTrial([]);
  empty.timers.get(8000)();await assert.rejects(empty.done,/超时/);
  assert.equal(empty.events.size,0);
});
const config={iceServers:[{urls:'turn:example.test?transport=tcp'},{urls:'turns:example.test?transport=tcp'}]};
test('original automatic route remains default, UDP is explicit with unmodified relay retry',()=>{
  const normal=mediaRoute(config,0,null,false);
  assert.equal(normal.iceTransportPolicy,'all');
  assert.deepEqual(normal.iceServers,config.iceServers);
  const udp=mediaRoute(config,0,'udp',false);
  assert.equal(udp.iceTransportPolicy,'relay');
  assert.equal(udp.iceServers.length,1);
  assert.equal(udp.iceServers[0].urls[0],'turn:example.test?transport=udp');
  const retry=mediaRoute(config,1,'udp',false);
  assert.equal(retry.iceTransportPolicy,'relay');
  assert.equal(retry.iceServers[0].urls,'turn:example.test?transport=tcp');
  assert.equal(retry.iceServers[1].urls,'turns:example.test?transport=tcp');
});
test('no relay or TLS-only never forces UDP or disables original Firefox fallback',()=>{
  assert.equal(mediaRoute({},0,'udp',false).iceTransportPolicy,'all');
  assert.equal(mediaRoute({iceServers:[config.iceServers[1]]},0,'udp',false).iceTransportPolicy,'all');
  assert.equal(mediaRoute(config,0,null,true).iceServers[0].urls.length,2);
});
test('a delayed config from an old session cannot create a new connection',async()=>{
  const demo={ws:{}};
  const main=fs.readFileSync(path.join(__dirname,'demo.js'),'utf8');
  const connect=main.slice(main.indexOf('async function connectRtc('),main.indexOf('function waitListener('));
  const start=vm.runInNewContext(connect+';connectRtc',{demo,leaving:false,fetch:async()=>{
    demo.ws={};return {ok:true,json:async()=>config};
  }});
  await start();
});

test('dedicated cloud combines both tracks on first attempt and preserves the old relay fallback',()=>{
  const single={...config,bundlePolicy:'max-bundle'};
  for(const firefox of [false,true])for(const route of [null,'udp']){
    const first=mediaRoute(single,0,route,firefox);
    assert.equal(first.bundlePolicy,'max-bundle');
    const next=mediaRoute(single,1,route,firefox);
    assert.equal(next.bundlePolicy,undefined);
    assert.equal(next.iceTransportPolicy,'relay');
    assert.deepEqual([].concat(next.iceServers[1].urls),['turns:example.test?transport=tcp']);
  }
  assert.equal(single.bundlePolicy,'max-bundle');
  assert.equal(mediaRoute(config,0,null,false).bundlePolicy,undefined);
});
