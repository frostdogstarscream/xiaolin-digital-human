'use strict';
const assert=require('node:assert/strict');
const test=require('node:test');
const {qualify,readCodec,streamGuard}=require('./rtc_lab_decode.cjs');
const vm=require('node:vm');

test('one stream, fixed stats identity and no exported identifiers',()=>{
  const fn=vm.runInNewContext('('+streamGuard.toString()+')',{window:{}});
  const track={id:'example',ssrc:123,kind:'video'},codec={payloadType:117,clockRate:90000};
  assert.deepEqual(JSON.parse(JSON.stringify(fn(track,codec,true))),{sameStream:true,pt:117,clockRate:90000});
  assert.equal(fn({...track,id:'other'},codec,true).sameStream,false);
  assert.equal(fn(track,codec,true).sameStream,false);
  const audio={...track,kind:'audio'};
  assert.equal(fn(audio,codec,true).sameStream,true);
  assert.equal(fn(audio,codec,false).sameStream,false);
  assert.equal(fn(audio,codec,true).sameStream,false);
});

test('a changed payload or SSRC invalidates the observation',()=>{
  for(const [change,codec] of [[{ssrc:999},117],[{},103]]){
    const fn=vm.runInNewContext('('+streamGuard.toString()+')',{window:{}});
    const first={id:'track',kind:'video',ssrc:1};
    assert.equal(fn(first,{payloadType:117},true).sameStream,true);
    assert.equal(fn({...first,...change},{payloadType:codec},true).sameStream,false);
  }
});

test('no browser action before local fixture validation',async()=>{
  await assert.rejects(qualify(null,__filename),/Bad decoder card/);
});

test('discard the local observer adapter on sampling error',async()=>{
  const context={window:{pc:{connectionState:'connected',getStats(){throw Error('sample')}}}};
  const page={evaluate:f=>vm.runInNewContext('('+f.toString()+')()',context)};
  await assert.rejects(readCodec(page),/sample/);
  assert.equal(context.window.qwenDemo,undefined);
});
