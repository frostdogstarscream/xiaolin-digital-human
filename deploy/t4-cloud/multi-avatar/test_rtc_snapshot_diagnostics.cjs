'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const original=require('./rtc_standby_client.cjs');
const {diagnosticCopy,causes,loadSnapshot}=require('./rtc_snapshot_diagnostics.cjs');
const source=fs.readFileSync(path.join(__dirname,'rtc_standby_client.cjs'),'utf8');

function peer(t) {
  const host='fixture.invalid';
  const tr={type:'transport',dtlsState:'connected',selectedCandidatePairId:'p'};
  const pair={type:'candidate-pair',state:'succeeded',nominated:true,bytesSent:1,bytesReceived:2,
    localCandidateId:'local-fixture',remoteCandidateId:'remote-fixture'};
  const l={protocol:'udp',candidateType:'prflx',address:'local.invalid'};
  const r={protocol:'udp',address:host};
  const stats=new Map([['t',tr],['p',pair],['local-fixture',l],['remote-fixture',r]]);
  const pc={connectionState:'connected',iceConnectionState:'completed',getConfiguration:()=>({}),
    getStats:async()=>stats};
  const q={pc,ready:true,listening:true,mic:{},wakeState:'waiting',ws:{readyState:1}};
  const video={videoWidth:1080,videoHeight:1920};
  global.window={qwenDemo:q,standbyCounters:{mic:1},trialFrames:[[1,100,90,2,101]]};
  global.document={querySelector:()=>video};
  t.after(()=>{delete global.window;delete global.document;});
  return {pc,host,stats,pair,l,r,tr};
}

test('one read, original connection verdict and all original fields for each predicate',async t=>{
  const snapshot=loadSnapshot();
  const changes=[
    [[],()=>{}],
    [['transports'],x=>x.stats.set('t2',x.tr)],
    [['dtls'],x=>x.tr.dtlsState='failed'],
    [['nominated'],x=>x.pair.nominated=false],
    [['pair'],x=>x.pair.state='in-progress'],
    [['sent'],x=>x.pair.bytesSent=0],
    [['received'],x=>delete x.pair.bytesReceived],
    [['peer'],x=>x.pc.connectionState='disconnected'],
    [['local'],x=>x.l.protocol='tcp'],
    [['remote'],x=>x.r.protocol='tcp'],
    [[],x=>x.pc.iceConnectionState='disconnected'],
    [['dtls','pair','peer'],x=>{x.tr.dtlsState='closed';x.pair.state='failed';x.pc.connectionState='closed';}],
    [['transports','dtls','nominated','pair','sent','received','local','remote'],x=>x.stats.clear()]
  ];
  for(const [bad,alter]of changes){
    const x=peer(t);
    alter(x);
    const old=await original.snapshot(x.host);
    let reads=0;
    x.pc.getStats=async()=>{reads++;return x.stats;};
    const {connection,...row}=await snapshot(x.host);
    assert.deepEqual(row,old);
    assert.equal(reads,1);
    assert.equal(row.connected,bad.length===0);
    assert.deepEqual(causes(connection),bad);
  }
});

test('same peer state read for verdict and detail, including moving media',async t=>{
  const snapshot=loadSnapshot(),x=peer(t);
  let reads=0;
  Object.defineProperty(x.pc,'connectionState',{get:()=>++reads===1?'disconnected':'connected'});
  const row=await snapshot(x.host);
  assert.equal(reads,1);
  assert.equal(row.idle,true);
  assert.equal(row.connected,false);
  assert.equal(row.frames.length,1);
  assert.deepEqual(causes(row.connection),['peer']);
});

test('do not echo identifiers or unexpected text, and distinguish missing data from zero',async t=>{
  const snapshot=loadSnapshot(),x=peer(t);
  x.pair.bytesSent=0;delete x.pair.bytesReceived;
  x.pair.nominated=null;
  x.pc.iceConnectionState=x.tr.dtlsState=x.pair.state=x.l.protocol='fixture.invalid';
  const {connection:d}=await snapshot(x.host);
  assert.deepEqual(d,{transports:1,dtls:'other',pair:'other',peer:'connected',
    ice:'other',nominated:null,local:'other',remote:'udp',sent:'zero',received:'missing'});
  assert.doesNotMatch(JSON.stringify(d),/fixture|invalid/);
  assert.equal(causes(null).length,9);
});
test('reject changed expressions or reinstrumentation',()=>{
  assert.throws(()=>diagnosticCopy(diagnosticCopy(source)),/Unexpected/);
  assert.throws(()=>diagnosticCopy(source.replace('bytesSent>0','bytesSent>1')),/Unexpected/);
  assert.throws(()=>diagnosticCopy(source+source),/Unexpected/);
});
