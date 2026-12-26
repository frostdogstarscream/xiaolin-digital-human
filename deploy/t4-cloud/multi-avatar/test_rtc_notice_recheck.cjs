'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {createReader,checkingStamp}=require('./rtc_notice_recheck.cjs');
const api=require('../../../avatar-2d/experiments/qwen-realtime-v2/rtc_media_grace.js');
const {check}=require('./rtc_lab_receiver.cjs');

function replay(options={}){
  let ms=0,next=0,frames=100,active=true;
  const result={reads:[]},snapshots=[];
  function make(i){
    const at=100+i;
    const track=kind=>({id:kind,type:'inbound-rtp',ssrc:kind==='video'?8:9,kind,
      bytesReceived:at*200,packetsReceived:at,timestamp:at,framesDecoded:at,transportId:'t'});
    const rows=new Map([
      ['t',{id:'t',type:'transport',selectedCandidatePairId:'p',dtlsState:'connected',selectedCandidatePairChanges:2}],
      ['p',{type:'candidate-pair',id:'p',transportId:'t',state:i%2?'succeeded':'in-progress',
        nominated:true,localCandidateId:'l',remoteCandidateId:'r'}],
      ['audio',track('audio')],['video',track('video')]]);
    options.edit?.(rows,i);
    return rows;
  }
  const read=createReader({stamp:checkingStamp,api,result,
    live:()=>active,readAt:()=>ms,now:()=>ms,
    video:{getVideoPlaybackQuality:()=>({totalVideoFrames:frames,droppedVideoFrames:0})},
    get:async()=>{
      const rows=make(next++);
      snapshots.push(rows);ms+=next===1?options.initial??1:options.second??1;
      if(next===2&&options.closeLate)active=false;
      return rows;
    },
    wait:async n=>{ms+=options.lag??n;frames++;if(options.close)active=false;},
    report:s=>({issues:s.get('p').state==='succeeded'?[]:['pair'],
      detail:{pair:s.get('p').state},relay:options.relay??'tcp'})
  });
  return {read,result,snapshots};
}

test('the bounded experiment only accepts the guarded TCP case',()=>{
  const notice={arm:'B',delay:300,policy:'B'};
  const options={notice,duration:14,server:{urls:'turn:127.0.0.1:5773?transport=tcp',credential:'',username:''}};
  check(options);
  for(const extra of [{notice:{...notice,arm:'A'}},{notice:{...notice,policy:'C'}},
    {server:null},{notice:{...notice,overflow:true}}])
    assert.throws(()=>check({...options,...extra}),/notice/);
});

test('only the new success counts, exactly one extra read per notice',async()=>{
  const {read,result,snapshots}=replay();
  assert.equal(await read(),snapshots[1]);
  assert.equal(result.probe.outcome,'confirmed');
  assert.equal(snapshots[0].get('p').state,'in-progress');
  assert.equal(result.probe.first.detail.pair,'in-progress');
  assert.deepEqual(result.reads[0].issues,[]);
  assert.equal(await read(),snapshots[2]);
  assert.equal(snapshots.length,3);
  assert.doesNotMatch(JSON.stringify(result),/ssrc|[cC]andidateId|[tT]ransportId/);
});

test('no extra read after close, time loss, unknown selection or a different path',async()=>{
  for(const options of [{initial:32},{close:true},{lag:157},{lag:10},{relay:'direct'},
    {edit:r=>delete r.get('t').selectedCandidatePairChanges},
    {edit:r=>r.get('video').transportId='other'},{edit:r=>r.get('audio').timestamp=0}]){
    const {read,snapshots}=replay(options);
    assert.equal(await read(),snapshots[0]);
    assert.equal(snapshots.length,1);
  }
});

test('a stale second view or changes in ownership, selection or media cannot supersede checking',async()=>{
  for(const [field,k,v]of [['t','selectedCandidatePairChanges',4],['p','state','in-progress'],
      ['p','remoteCandidateId','other'],['audio','ssrc',42],['audio','timestamp',100],
      ['video','framesDecoded',100],['audio','bytesReceived',20000],['video','packetsReceived',100]]){
    const {read,result,snapshots}=replay({edit:(r,i)=>{if(i)r.get(field)[k]=v;}});
    assert.equal(await read(),snapshots[0]);
    assert.notEqual(result.probe.outcome,'confirmed');
    assert.deepEqual(result.reads[0].issues,['pair']);
  }
});

test('an in-flight repeat cannot override the 180 ms limit or revocation',async()=>{
  for(const options of [{second:79},{closeLate:true}]){
    const {read,result,snapshots}=replay(options);
    assert.equal(await read(),snapshots[0]);
    assert.equal(result.probe.outcome,'cancel');
  }
});
