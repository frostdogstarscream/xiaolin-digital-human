'use strict';
// Re-evaluate the per-device JSON lines and export numeric counters only.
const {plan,evaluate}=require('./rtc_entry_loopback.cjs');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const labels=['pilot','limits','main'];
const groups=['masked','first','second','withdrawn'];
const main=['pre','reads','invalid','elapsed','frames','duplicates','gaps','wrong'];
const optional=['firstAt','firstLevelAt','cut','age'];
const header=['device','group','position','arm','packet_ms','case',...main,...optional,
              ...groups.flatMap(name=>[name+'_total',name+'_passed'])];
function count(n){assert(Number.isSafeInteger(n)&&n>=0&&n<=1000000,'invalid counter');}
function series(device,records){
  assert(['dev','edge'].includes(device));
  assert.equal(records.length,labels.length);
  const result=[];
  const version=records[0].version;
  assert.equal(typeof version,'string');
  assert(/^\d+\.\d+\.\d+\.\d+$/.test(version));
  for(const [index,group] of labels.entries()){
    const record=records[index],items=plan(group);
    assert.equal(record.version,version);
    assert.equal(record.kind,group);
    assert.equal(record.blocked,0);
    assert(Array.isArray(record.rows));
    assert.equal(record.rows.length,items.length);
    for(const [i,item] of items.entries()){
      const [arm,ms,scenario]=item,r=record.rows[i];
      assert.deepEqual(r.issues,[]);
      assert.equal(r.actual,true);assert.equal(r.ready,true);
      for(const key of main)count(r[key]);
      for(const key of optional)if(r[key]!==null)count(r[key]);
      for(const key of groups){
        const {total,passed}=r[key];
        count(total);count(passed);
        assert(passed<=total&&total<=r.masked.total&&passed<=r.masked.passed);
      }
      assert(r.invalid<=r.reads&&r.first.total+r.second.total<=r.masked.total);
      assert(r.first.passed+r.second.passed<=r.masked.passed);
      assert.equal(r.firstAt===null,r.masked.passed===0);
      assert.equal(r.age===null,r.masked.passed===0);
      assert.equal(r.cut===null,r.withdrawn.total===0);
      assert(r.firstLevelAt!==null&&r.firstLevelAt<=r.elapsed);
      if(r.firstAt!==null)assert(r.firstAt<=r.elapsed);
      assert.deepEqual(evaluate(item,r),[]);
      result.push([device,group,i+1,arm,ms,scenario,...main.map(k=>r[k]),...optional.map(k=>r[k]),
                   ...groups.flatMap(k=>[r[k].total,r[k].passed])]);
    }
  }
  return result;
}
function csv(dev,edge){
  return [header,...series('dev',dev),...series('edge',edge)].map(r=>r.join(',')).join('\n')+'\n';
}
module.exports={series,csv};
if(require.main===module){
  // Each argument contains the three emitted JSON lines for one machine.
  const read=f=>fs.readFileSync(f,'utf8').trim().split(/\r?\n/).map(line=>JSON.parse(line));
  const [dev,edge,target]=process.argv.slice(2);
  fs.writeFileSync(target,csv(read(dev),read(edge)),{flag:'wx'});
}
