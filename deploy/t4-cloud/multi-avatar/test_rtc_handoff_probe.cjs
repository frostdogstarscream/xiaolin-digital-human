'use strict';
const assert=require('node:assert/strict');
const test=require('node:test');
const vm=require('node:vm');
const {observeHandoff}=require('./rtc_handoff_probe.cjs');

test('a clean release is attached to the retiring TCP peer alone',()=>{
  let t=100,tick,ready;
  class WS{
    constructor(url){this.url=url;}
    send(value){this.sent=value;}
    addEventListener(k,fn){this[k]=fn;}
  }
  const source={location:{origin:'https://127.0.0.1:6445'},WebSocket:WS,URL,
    performance:{now:()=>t},trialEvents:[],qwenDemo:{pc:{connectionState:'connected'}},
    document:{getElementById:()=>({requestVideoFrameCallback(fn){tick=fn;}}),
      addEventListener(k,fn){ready=fn;}}};
  source.window=source.top=source;
  vm.runInNewContext('('+observeHandoff.toString()+')()',source);
  ready();
  const ws=new source.WebSocket('wss://127.0.0.1:6445/ws');
  const tcp={probe:false,selected:'tcp'};
  source.trialEvents.push(tcp,{probe:true});
  tick(100,{presentationTime:95});
  t=120;tick(119,{presentationTime:116});
  ws.send('not exported');
  ws.send(JSON.stringify({type:'release_standby'}));
  t=121;tcp.closedMs=t;
  t=170;ws.close({code:4012,wasClean:true});
  t=171;new source.WebSocket('wss://127.0.0.1:6445/ws');
  source.trialEvents.push({probe:false,selected:'udp'});
  t=975;tick(975,{presentationTime:974});
  assert.deepEqual(tcp,{probe:false,selected:'tcp',firstCallback:100,lastCallback:120,
    firstPresent:95,lastPresent:116,releaseMs:120,requestCount:1,closedMs:121,ackMs:170,
    confirmed:true,wsNextMs:171});
  assert.equal(source.trialEvents.at(-1).firstPresent,974);
  assert.equal(ws.sent,JSON.stringify({type:'release_standby'}));
  assert.equal(JSON.stringify(source.trialEvents).includes('not exported'),false);
});
