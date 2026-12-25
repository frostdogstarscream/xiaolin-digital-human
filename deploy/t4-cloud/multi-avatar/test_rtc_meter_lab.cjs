'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {validate}=require('./rtc_meter_lab.cjs');

test('only compare isolated passive observation on direct calibration scenarios',()=>{
  for(const arm of ['A','B'])for(const schedule of ['cluster','clean']){
    const valid={arm,schedule,meter:true};
    validate(valid);
    for(const invalid of [null,{...valid,meter:1},{...valid,arm:'C'},{...valid,schedule:'once'},
          {...valid,origin:'remote'},{...valid,receiver:1}])assert.throws(()=>validate(invalid));
  }
});
