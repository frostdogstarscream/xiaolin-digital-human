'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {target}=require('./portable_edge.cjs');

test('keep studio handoff local and reject alternate authority or path',()=>{
  const value='http://127.0.0.1:49320/#'+'a'.repeat(43);
  assert.equal(target(value),'http://127.0.0.1:49320');
  for(const other of ['http://127.1:49320','http://name@127.0.0.1:49320','http://localhost:49320',
    'http://192.0.2.7:49320','http://127.0.0.1:443','http://[::1]:49320','https://127.0.0.1:49320']){
    assert.throws(()=>target(other+value.slice(value.indexOf('/#'))));
  }
  for(const url of [value.replace('/#','/x/../#'),value.replace('#','?x#'),value.slice(0,-1),
    value+'a',value.replace('#a','#%')])assert.throws(()=>target(url));
});
