'use strict';
const assert = require('node:assert/strict');
const {test} = require('node:test');
const {flaggedTrain, scoreTagged, PERIOD, LEAD, LENGTH} = require('./rtc_phrase_identity.cjs');
const {speechScore}=require('./rtc_speech_score.cjs');

function fixture() {
  let seed = 440;
  const ref = Array.from({length:PERIOD/4}, (_,i) => {
    seed = (Math.imul(seed,1664525)+1013904223)>>>0;
    return i<9300 ? (seed/0x100000000-0.5)*0.16 : 0;
  });
  const x = Float32Array.from(ref.flatMap(v => [v,v,v,v]));
  return {ref,x,y:flaggedTrain(x)};
}

function check(ref,y,reasons) {
  const result=scoreTagged(ref,y);
  assert.deepEqual(result.phrases.map(q=>q.reason),reasons);
  for(const q of result.phrases) {
    assert.equal(q.matched+q.unknown+q.unmatched,53);
    if(q.reason!=='scored') {
      assert.equal(q.unknown,53);
      assert.equal(q.head,undefined);
      assert.equal(q.scores,undefined);
    }
  }
  return result;
}
const full = Array(6).fill('scored');

test('exact tagged train keeps all phrase positions, including offsets outside legacy search', () => {
  const {ref,x,y}=fixture();
  for(let i=0; i<6; ++i) {
    const start = LEAD+i*PERIOD;
    assert.deepEqual(y.subarray(start,start+PERIOD-LEAD),x.subarray(0,PERIOD-LEAD));
  }
  const z=new Float32Array(y.length+24583);
  z.set(y,24583);
  const {phrases,tags}=check(ref,z,full);
  assert.ok(phrases.every(q=>q.matched===53 && q.scores.every(v=>v[0]===24583)));
  assert.deepEqual(tags.map(t=>t.at),Array.from({length:7},(_,i)=>24583+i*PERIOD));
});

test('an absent sixth repeat cannot borrow audio from a delayed fifth', () => {
  const {ref,x,y}=fixture();
  const v=new Float32Array(y.length);
  for (let i=0; i<5; ++i) v.set(x,i*PERIOD+(i===4?32000:0));
  assert.ok(speechScore(ref,v,6).speech[5].every(Boolean));
  const z=new Float32Array(y.length+32000);
  z.set(y.subarray(0,4*PERIOD));
  z.set(y.subarray(4*PERIOD,5*PERIOD+LENGTH),4*PERIOD+32000);
  const data=check(ref,z,['scored','scored','scored','span','scored','boundary']);
  assert.equal(data.phrases[4].matched,53);
  assert.equal(data.tags[6].status,'missing');
});

test('silenced speech with valid boundaries is counted as missing', () => {
  const {ref,y}=fixture();
  y.fill(0,2*PERIOD+LENGTH,3*PERIOD);
  assert.deepEqual(check(ref,y,full).phrases.map(r=>r.unmatched),[0,0,53,0,0,0]);
});

test('missing or duplicate boundary prevents scoring either adjacent phrase', () => {
  const {ref,y}=fixture();
  for (const kind of ['missing','duplicate']) {
    const z=y.slice();
    if(kind==='missing') z.fill(0,2*PERIOD,2*PERIOD+LENGTH);
    else z.copyWithin(2*PERIOD+2000,2*PERIOD,2*PERIOD+LENGTH);
    const data=check(ref,z,['scored','boundary','boundary','scored','scored','scored']);
    assert.equal(data.tags[2].status,kind);
  }
});

test('swapped and stretched boundaries remain inconclusive', () => {
  const {ref,y}=fixture();
  const z=y.slice();
  z.copyWithin(PERIOD,2*PERIOD,2*PERIOD+LENGTH);
  z.set(y.subarray(PERIOD,PERIOD+LENGTH),2*PERIOD);
  check(ref,z,Array(6).fill('order'));
  const stretched=new Float32Array(y.length+13000);
  stretched.set(y.subarray(0,40000));
  stretched.set(y.subarray(40000),53000);
  check(ref,stretched,['span',...full.slice(1)]);
});

test('refuse non-silent marker slots, invalid input, or too long a recording', () => {
  const {ref,x,y}=fixture();
  x[PERIOD-LEAD+2]=0.01;
  assert.throws(()=>flaggedTrain(x),/silent/);
  assert.throws(()=>flaggedTrain(x.slice(1)),/silent/);
  assert.throws(()=>scoreTagged(ref,new Float32Array(400001)),/track/);
  y[3]=NaN;
  assert.throws(()=>scoreTagged(ref,y),/track/);
  check(ref,new Float32Array(0),Array(6).fill('boundary'));
});
