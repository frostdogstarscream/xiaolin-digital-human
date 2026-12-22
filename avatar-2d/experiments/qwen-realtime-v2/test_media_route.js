const assert=require('node:assert/strict');
const test=require('node:test');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const src=fs.readFileSync(path.join(__dirname,'demo.js'),'utf8');
const fragment=src.slice(src.indexOf('function mediaRoute('),src.indexOf('function waitListener('));
const {mediaRoute}=vm.runInNewContext(fragment+';({mediaRoute})');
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
  const start=vm.runInNewContext(fragment+';connectRtc',{demo,leaving:false,fetch:async()=>{
    demo.ws={};return {ok:true,json:async()=>config};
  }});
  await start();
});
