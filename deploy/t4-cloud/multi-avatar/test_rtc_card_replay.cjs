'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {reference,select,begin,check}=require('./rtc_card_replay.cjs');

test('cannot substitute arbitrary input',()=>{
  for (const data of [null, 'bad', Buffer.alloc(98344)]) assert.throws(()=>reference(data));
});

test('use only the selected original transport, preserving TLS boundaries',()=>{
  const config={iceServers:[{urls:['stun:example.test','turns:example.test?transport=tcp']},
    {urls:['turn:example.test?transport=tcp','turn:example.test?transport=udp']}]};
  assert.equal(select(config,'direct'),config);
  for (const route of ['udp','tcp']){
    const policy=select(config,route);
    assert.equal(policy.iceTransportPolicy,'relay');
    assert.deepEqual(policy.iceServers,[{urls:['turn:example.test?transport='+route]}]);
  }
  assert.equal(config.iceServers.length,2);
  assert.throws(()=>select(config,'bad'));
  assert.throws(()=>select({iceServers:[config.iceServers[0]]},'tcp'));
});

test('require the original peer generation and exactly one replay',()=>{
  const key='b'.repeat(12);
  const h={release_id:key,standby_fixture:{version:1,model:0,external:0},
    video_fps:50,render_error:null,session_present:true,rtc_connected:true,
    provider_connected:false,video_codec:'H264',wake_listening:true,
    replay:{sent:1,blocked:0,samples:295032,enqueue_us:100},audio_queue:0,same_generation:true};
  check(h,key,true);
  for(const change of [{provider_connected:true},{audio_queue:1},{same_generation:false},{wake_listening:false},
    {replay:{...h.replay,sent:2}},{replay:{...h.replay,blocked:1}},{replay:{...h.replay,samples:1}}]){
    assert.throws(()=>check({...h,...change},key,true));
  }
  assert.throws(()=>check(h,key,false));
  check({...h,replay:{sent:0,blocked:0,samples:0}},key,false);
});

test('receiver ignores warmup, closes frames and erases derived and decoded buffers',async()=>{
  let n=0,closed=0,sent=0,cleared,paused;
  const key='a'.repeat(12);
  const reader={
    async read(){
      if(n===32)return new Promise(r=>{paused=r;});
      const t=n++*10000;
      return {value:{sampleRate:48000,numberOfFrames:480,numberOfChannels:1,timestamp:t,
        copyTo(block){block.fill(.125);},close(){closed++;}}};
    },
    async cancel(){paused({done:true});}
  };
  global.location={origin:'https://127.0.0.1:6445'};
  global.document={hidden:false};
  global.MediaStreamTrackProcessor=class{constructor(){this.readable={getReader:()=>reader};}};
  const pc={getReceivers:()=>[{track:{kind:'audio',readyState:'live'}}],connectionState:'connected'};
  const ws={readyState:1,send(msg){
    sent++;assert.equal(n,20);assert.deepEqual(JSON.parse(msg),{type:'rtc_calibration',key});
  }};
  global.window={trialPeers:1,MediaStreamTrackProcessor,qwenDemo:{pc,ws,ready:true,listening:true,wakeState:'waiting'}};
  try{
    await begin(key);
    await new Promise(r=>setImmediate(r));
    assert.equal(sent,1);
    const m=window.captureCard;
    await m.stop();
    const ref=[1,2];
    const out=m.score(ref,(_,pcm,cycles)=>{
      assert.equal(cycles,6);
      assert.equal(pcm.length,12*160);
      assert.ok(pcm.every(x=>x===.125));
      cleared=pcm;
      return {};
    });
    assert.equal(out.spanUs,110000);
    assert.equal(out.reads,12);
    assert.equal(out.early+out.late,0);
    assert.equal(closed,32);
    assert.equal(window.captureCard,undefined);
    assert.ok(cleared.every(x=>x===0));
    assert.deepEqual(ref,[0,0]);
    await assert.rejects(m.stop());
  } finally {
    delete global.location; delete global.document; delete global.window; delete global.MediaStreamTrackProcessor;
  }
});
