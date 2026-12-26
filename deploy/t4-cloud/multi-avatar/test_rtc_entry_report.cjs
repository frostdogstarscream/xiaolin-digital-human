'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {plan}=require('./rtc_entry_loopback.cjs');
const {csv,series}=require('./rtc_entry_report.cjs');

function fixture(){
  return ['pilot','limits','main'].map(kind=>({kind,version:'1.2.3.4',blocked:0,
    rows:plan(kind).map(([arm,ms,scenario])=>{
      const armed=arm==='B'&&scenario!=='no-prior';
      const use=armed&&scenario!=='early', revoke=use&&scenario!=='normal';
      const n=2400/ms;
      return {
        arm,ms,scenario,actual:true,ready:true,armed,issues:[],pre:4,reads:7,invalid:0,
        elapsed:2400,frames:70,duplicates:0,gaps:0,wrong:0,
        firstAt:use?300:null,firstLevelAt:scenario==='early'?80:720,age:use?100:null,cut:revoke?960:null,
        masked:{total:n,passed:!use?0:revoke?14:Math.floor(n*.85)},
        first:{total:4,passed:use?4:0},second:{total:4,passed:use&&!revoke?4:0},
        withdrawn:{total:revoke?65:0,passed:0}
      };
    })
  }));
}
test('exports exactly two series with an ordinal, no private fields and empty unknown times',()=>{
  const dev=fixture();
  dev[0].rows[1].extra='never export this';
  const output=csv(dev,fixture());
  assert.equal(output.trim().split('\n').length,51);
  assert(!output.includes('never export'));
  assert(series('edge',dev)[0].includes(null));
});
test('changed order, missing stages, altered markers and stale counters fail review',()=>{
  for(const change of [
    r=>r.pop(),r=>r[1].rows.pop(),r=>r[2].rows.reverse(),
    r=>r[0].rows[0].ms=40,r=>r[2].rows[1].second.passed--,
    r=>r[1].rows[0].masked.passed=1,r=>r[0].rows[0].first.total=-1,
    r=>r[0].rows[1].cut=1,r=>r[1].rows[0].firstLevelAt=null,
    r=>r[2].rows[1].pre=true,r=>r[2].rows[1].frames='200',
    r=>r[1].blocked=1,r=>r[1].version='2.3.4.5',r=>r[0].rows[0].issues=['bad']
  ]){
    const a=fixture();change(a);
    assert.throws(()=>series('dev',a),String(change));
  }
});
