'use strict';
const assert=require('node:assert/strict');
const {test}=require('node:test');
const {check}=require('./rtc_path_lab.cjs');
const {validate}=require('./rtc_pulse_lab.cjs');

test('only the registered transitions are accepted by the pulse driver',()=>{
  const config={action:'start',url:'ws://127.0.0.1:31333/'+'ab'.repeat(16),arm:'B'};
  for(const event of ['quiet','wake','speech','visibility','between','quiet_udp']){
    const start={...config,event};
    check(start);
    validate(start);
    assert.throws(()=>check({...start,url:config.url.replace('127.0.0.1','example.invalid')}));
  }
  for(const event of [null,undefined,'',false,'manual','quiet-udp','__proto__',{}])
    assert.throws(()=>validate({...config,event}));
});
