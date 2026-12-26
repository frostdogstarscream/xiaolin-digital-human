'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {check}=require('./rtc_lab_receiver.cjs');

test('decoded speech requires an isolated 20 second window',()=>{
  const ok={duration:20,speech:true};
  check(ok);
  for(const bad of [{duration:18},{gap:{}},{fixture:'x'},{speech:1},{speech:'true'}])
    assert.throws(()=>check({...ok,...bad}));
});

test('only literal loopback, a high port and one transport',()=>{
  const server={username:'ephemeral',credential:'ephemeral',urls:'turn:127.0.0.1:15763?transport=tcp'};
  check({duration:2,server:null});
  check({duration:100,server});
  check({duration:12,server:{...server,urls:server.urls.replace('tcp','udp')}});
  for(const urls of [server.urls.replace('127.0.0.1','192.0.2.1'),server.urls.replace('tcp','tls'),
    server.urls.replace('15763','0009'),server.urls.replace('15763','65536'),server.urls+'&test',
    [server.urls],null]){
    assert.throws(()=>check({duration:3,server:{...server,urls}}),/server/);
  }
  assert.throws(()=>check({duration:3,server:{...server,extra:true}}),/server/);
});
test('capture length is bounded by the media clock',()=>{
  for(const duration of [0,1,-1,2.5,101,NaN,'10',undefined])
    assert.throws(()=>check({duration,server:null}),/duration/);
});
