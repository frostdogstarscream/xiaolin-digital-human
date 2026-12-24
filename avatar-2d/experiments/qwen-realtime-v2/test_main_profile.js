'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {mainApproval} = require('./rtc_transport.js');
const site = {origin:'https://127.0.0.1:6445',search:'?rtc_route=tcp&rtc_main=verified'};

test('only a verified first connection at the isolated origin tests the decoder', async () => {
  const seen=[];
  const client={isSecureContext:true,VideoDecoder:{isConfigSupported:async config=>{
    seen.push(config);
    return {supported:true};
  }}};
  for (const [value,retry,info] of [[undefined,0,site],[6800,1,site],['6800',0,site],
       [6800,0,{...site,origin:'https://127.0.0.1:6444'}],[6800,0,{...site,search:''}]]){
    assert.equal(await mainApproval(value,retry,info,client),false);
  }
  assert.equal(seen.length,0);
  assert.equal(await mainApproval(6800,0,site,client),true);
  assert.deepEqual(seen,[{codec:'avc1.4d002a',codedWidth:1080,codedHeight:1920,optimizeForLatency:true}]);
});

test('missing, invalid, failing and slow decoder checks all keep the ordinary offer', async () => {
  for (const isConfigSupported of [undefined, ()=>({supported:1}),()=>({supported:false}),
         ()=>{throw Error();},async()=>{throw Error();},()=>new Promise(()=>{})]){
    assert.equal(await mainApproval(6800,0,site,{isSecureContext:true, VideoDecoder:{isConfigSupported}}),false);
  }
});
