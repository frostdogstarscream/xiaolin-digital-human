'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {check}=require('./rtc_lab_receiver.cjs');

test('the notice trial cannot run outside the fixed silent grid protocol',()=>{
  const good={duration:14,notice:{arm:'A',delay:300}};
  check(good);
  check({...good,notice:{arm:'B',delay:2400}});
  for(const notice of [null,false,{},'B',{arm:'A',delay:'300'},{arm:'a',delay:300},
    {arm:'B',delay:299},{arm:'B',delay:300,extra:1}])
    assert.throws(()=>check({...good,notice}),/notice/);
  for(const extra of [{duration:13},{fixture:true},{gap:{}},{speech:true}])
    assert.throws(()=>check({...good,...extra}));
});

test('the snapshot is from the nominated transport, contains no identifiers and never infers UDP relay',()=>{
  const {evidence}=require('./rtc_notice_lab.cjs');
  const {detail,causes}=require('./rtc_snapshot_diagnostics.cjs');
  const rows=new Map([['t',{type:'transport',dtlsState:'connected',selectedCandidatePairId:'private-pair'}],
    ['other',{type:'candidate-pair',state:'succeeded'}],
    ['private-pair',{type:'candidate-pair',state:'in-progress',nominated:true,bytesReceived:1,bytesSent:9,
      localCandidateId:'l',remoteCandidateId:'r'}],
    ['l',{protocol:'udp',candidateType:'relay',relayProtocol:'tcp'}],['r',{protocol:'udp'}]]);
  const pc={connectionState:'connected',iceConnectionState:'completed'};
  const take=()=>evidence(rows,pc,detail,causes);
  assert.deepEqual(take().issues,['pair']);
  assert.equal(take().relay,'tcp');
  assert.doesNotMatch(JSON.stringify(take()),/private|CandidateId/);
  delete rows.get('l').relayProtocol;
  assert.equal(take().relay,'unknown');
  rows.delete('private-pair');
  assert.ok(take().issues.includes('nominated'));
  rows.set('z',{type:'transport'});
  assert.ok(take().issues.includes('transports'));
});
