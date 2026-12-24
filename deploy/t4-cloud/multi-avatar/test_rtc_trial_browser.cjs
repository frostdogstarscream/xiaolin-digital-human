'use strict';
const assert=require('node:assert/strict');
const test=require('node:test');
const {runTrial,instrument}=require('./rtc_trial_browser.cjs');
const release='abcd01234567';
const health={release_id:release,model:'qwen-audio-3.1-realtime-flash',avatar_id:'peizong',
  session_present:false,rtc_connected:false};

test('reject any mixed model, non-test role, different release or active session',async()=>{
  for(const patch of [{model:'plus'},{avatar_id:'xiaolin'},{release_id:'other'},
                      {rtc_connected:true},{session_present:true},{render_error:'unavailable'}]){
    await assert.rejects(runTrial({health:{...health,...patch},release,mode:'weak'}),/Expected idle/);
  }
  await assert.rejects(runTrial({health,release,mode:'relay_unknown'}),/Unknown B3/);
});

test('only the approved plain TURN endpoint is redirected to the chosen loopback port',async()=>{
  const origin='turn:192.0.2.94:6478?transport=tcp';
  for(const [mode,port] of [['weak',19485],['tcp_probe',19486],['weak_probe',19487]]){
    const scripts=[];
    const page={goto:url=>url,addInitScript:(fn,arg)=>scripts.push([fn,arg])};
    await instrument(page,mode);
    const [init,arg]=scripts[0];
    const window={RTCPeerConnection:class {constructor(config){this.config=config;}}};
    require('node:vm').runInNewContext('('+init.toString()+')(arg)',{window,arg});
    const make=urls=>new window.RTCPeerConnection({iceServers:[{urls}]}).config;
    assert.throws(()=>make('turns:192.0.2.94:6478?transport=tcp'),/No matching/);
    assert.throws(()=>make('turn:other:6478?transport=tcp'),/No matching/);
    const config=make([origin,'stun:xyz']);
    assert.equal(config.iceTransportPolicy,'relay');
    assert.equal(config.iceServers[0].urls.join(','),'turn:127.0.0.1:'+port+'?transport=tcp');
    assert.equal(page.goto('/'),'/?rtc_route=tcp');
  }
});

test('capture diagnostics even on a failed measurement and close the page',async()=>{
  const events=[];
  const browser={newPage:async()=>({
    goto:()=>{},addInitScript:()=>{},
    evaluate:async()=>({frames:[[1,2,3,4,5]]}),close:()=>events.push('closed')
  })};
  const run=async(wrapper,origin,scenario)=>{
    assert.equal(origin,'https://127.0.0.1:6445');
    assert.equal(scenario,'relay_tcp');
    const page=await wrapper.newPage({});
    try{throw Error('measurement failed');}finally{await page.close();}
  };
  await assert.rejects(runTrial({browser,release,health,mode:'weak',run,
    collect:data=>events.push(data.frames.length)}),/measurement failed/);
  assert.deepEqual(events,[1,'closed']);
});
