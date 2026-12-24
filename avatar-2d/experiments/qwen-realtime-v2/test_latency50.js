// Run directly with Node. Execute the same AudioWorklet and timer as the page.
const assert=require('node:assert/strict');
const test=require('node:test');
const vm=require('node:vm');
const {micProcessorCode:code,TurnLatency,keepCaptureClock:keep}=require('./capture_session.js');

for(const sampleRate of [44100,48000]){
  for(const packetMs of [20,40,100]){
    test('PCM16 at '+sampleRate+' Hz, '+packetMs+' ms per packet',()=>{
      const packets=[],processors={};
      const ctx={sampleRate,AudioWorkletProcessor:class {
        constructor(){this.port={postMessage:p=>packets.push(p)};}
      },registerProcessor:(key,cls)=>processors[key]=cls};
      vm.runInNewContext(code,ctx);
      const mic=new processors['avatar-mic']({processorOptions:{packetMs}});
      for(let i=0;i<sampleRate;i+=128){
        ctx.currentFrame=i;
        mic.process([[new Float32Array(Math.min(128,sampleRate-i)).fill(0.5)]]);
      }
      assert.equal(packets.length,1000/packetMs);
      packets.forEach(({pcm,db,at},i)=>{
        assert.equal(pcm.byteLength,packetMs*32);
        assert.ok(Math.abs(at-(i+1)*packetMs)<0.03);
        assert.equal(db,-6);
      });
    });
  }
}

function ready(timer){
  timer.input(-20,1000,-40);
  timer.event({type:'speech_started'},1080);
  timer.input(-60,1500,-40);
  timer.event({type:'speech_stopped'},1600);
  timer.event({type:'response_started',response_id:'r'},1710);
}
test('clock pilot is separate and disposed, only on Windows Chromium',()=>{
  const tone={frequency:{},start(){this.started=true},stop(){this.started=false}},
        level={gain:{}},destination={};
  for(const node of [tone,level]){
    node.connect=target=>node.target=target;
    node.disconnect=()=>node.target=null;
  }
  const ctx={createOscillator:()=>tone,createGain:()=>level,destination};
  for(const ua of ['Windows Firefox/120','Linux Chrome/130'])assert.equal(keep(ctx,ua),null);
  const stop=keep(ctx,'Windows NT 10.0 Chrome/130');
  assert.equal(tone.started,true);
  assert.equal(tone.target,level);
  assert.equal(level.target,destination);
  assert.equal(level.gain.value,1e-6);
  stop();
  assert.ok(!tone.started&&!level.target&&!tone.target);
});
test('capture clock lag cannot shorten the elapsed time report',()=>{
  const rows=[];
  const t=new TurnLatency(row=>rows.push(row));
  t.input(-20,1000,-40,4000);
  t.event({type:'speech_stopped'},1600,4900);
  t.event({type:'response_started',response_id:'r'},1680,5020);
  t.event(playing,2000,5500);
  t.output(2200,5800);
  assert.deepEqual([rows[0].voice_to_remote_ms,rows[0].audio_clock_ms,
    rows[0].tail_to_stop_ms,rows[0].play_notice_to_sound_ms],[1800,1200,900,300]);
});
const playing={type:'playing',response_id:'r',pcm_to_play_ms:300,
  timing:{avatar_id:'xiaolin',source:'voice',vad_ms:600,stop_to_pcm_ms:230}};
test('separate verified second replies and exclude filler playback',()=>{
  const rows=[];
  const t=new TurnLatency((row,stats)=>rows.push({row,stats}));
  ready(t);t.event(playing,2100);t.output(2210);
  for(const filler of [true,false]){
    ready(t);
    t.event({type:'response_started',response_id:'second'},2350);
    t.event({...playing,response_id:'second',
      timing:{...playing.timing,tool_used:true,verified_reply:true,filler}},2500);
    t.output(2600);
  }
  assert.equal(rows.length,2);
  assert.equal(rows[1].stats.n,1);
  assert.equal(rows[1].row.tail_to_stop_ms,600);
  assert.equal(rows[1].row.voice_to_remote_ms,1600);
  assert.equal(rows[1].row.play_notice_to_sound_ms,100);
  assert.equal(rows[1].row.response_id,'second');
});
test('keep only the current mic boundary for a verified question during playback',()=>{
  for(const [source,followup,stop,expected] of [
    ['voice',true,3200,1000],['voice',false,3200,null],
    ['manual',true,3200,null],['voice',true,6500,null]]){
    const latency=new TurnLatency(()=>{});
    latency.event({type:'response_started',response_id:'old'},200);
    latency.input(-20,1000,-40);
    latency.event({type:'interrupted',source,followup},1500);
    assert.equal(latency.reply,null);
    latency.event({type:'speech_started'},1600);
    latency.event({type:'speech_stopped'},stop);
    assert.equal(latency.end,expected);
    assert.equal(latency.lastVoice,null);
  }
});
test('one measurement per response, independent of RTC and WS order',()=>{
  const rows=[];
  const t=new TurnLatency((row,stats)=>rows.push({row,stats}));
  ready(t);t.output(2210);t.event(playing,2250);t.output(2260);
  assert.equal(rows.length,1);
  assert.equal(rows[0].row.voice_to_remote_ms,1210);
  ready(t);t.event(playing,2100);t.output(2250);
  assert.equal(rows[1].stats.median,1230);
  ready(t);t.event({...playing,timing:{...playing.timing,avatar_id:'peizong'}},2150);t.output(2310);
  assert.equal(rows[2].stats.n,1);
  ready(t);t.event({...playing,timing:{...playing.timing,vad_ms:500}},2150);t.output(2290);
  assert.equal(rows[3].stats.n,1);
  ready(t);t.event({...playing,timing:{...playing.timing,model:'doubao-seeduplex-3.0'}},2150);t.output(2290);
  assert.equal(rows[4].stats.n,1);
});
test('separate native turn modes even without a fixed silence duration',()=>{
  const counts=[];
  const t=new TurnLatency((row,stats)=>counts.push(stats.n));
  for(const turn_mode of ['smart_turn','smart_turn_v2','smart_turn']){
    ready(t);t.event({...playing,timing:{...playing.timing,vad_ms:null,turn_mode}},2150);
    t.output(2310);
  }
  assert.deepEqual(counts,[1,1,2]);
});
test('ignore interrupted, tool, text, stale and unpaired replies',()=>{
  const t=new TurnLatency(()=>assert.fail('unmatched reply'));
  for(const type of ['interrupted','avatar_changed','provider_stopped','error']){
    ready(t);t.event({type},1790);t.event(playing,2100);t.output(2300);
  }
  for(const info of [{tool_used:true},{source:'text'}]){
    ready(t);t.event({...playing,timing:{...playing.timing,...info}},2100);t.output(2300);
  }
  ready(t);t.event(playing,2100);t.event({type:'playback_done',response_id:'r'},2300);t.output(3000);
  ready(t);t.event({...playing,response_id:'old'},2100);t.output(2200);
});
