'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {check}=require('./rtc_path_lab.cjs');

const target='127.0.0.1:32503';
const token='a1b2'.repeat(8);
const start={action:'start',url:'ws://'+target+'/'+token,arm:'A'};
const udp={username:'local',credential:'ephemeral',urls:'turn:'+target+'?transport=udp'};

test('a single canonical local signaling endpoint and known arm are required',()=>{
  for(const arm of ['A','B']) check({...start,arm});
  for(const arm of ['a',1,true,null,undefined,''])assert.throws(()=>check({...start,arm}));
  for(const invalid of ['192.0.2.7:32503','localhost:32503','127.0.0.1:80','127.0.0.1:65536',
    '127.1:32503','@'+target,'name@'+target,target+'/tmp/..','[::1]:32503']){
    assert.throws(()=>check({...start,url:start.url.replace(target,invalid)}));
  }
  for(const url of [start.url.replace('ws:','wss:'),start.url.slice(0,-1),start.url+'?',
    start.url+'#',start.url+'/next',start.url+'?other',start.url.replace(token,'z'.repeat(32))])
    assert.throws(()=>check({...start,url}));
});

test('both the preliminary and proof relay must use loopback UDP',()=>{
  const probe={action:'probe',stun:null,proofUdp:udp,udp};
  check(probe);
  for(const key of ['udp','proofUdp']) for(const bad of [undefined,null,
    {...udp,urls:udp.urls.replace('udp','tcp')},{...udp,urls:'turn:192.0.2.7:32503?transport=udp'}])
    assert.throws(()=>check({...probe,[key]:bad}));
  assert.throws(()=>check({...probe,stun:80}));
  assert.throws(()=>check({action:'other'}));
});
