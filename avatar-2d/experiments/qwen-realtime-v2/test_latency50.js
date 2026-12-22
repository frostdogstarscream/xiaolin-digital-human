// Run directly with Node. Execute the same AudioWorklet and timer as the page.
const assert=require('node:assert/strict');
const test=require('node:test');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'demo.js'),'utf8');
const unit=source.slice(source.indexOf('const micProcessorCode'),source.indexOf('const latency='));
const {code,TurnLatency}=vm.runInNewContext(unit+'\n;({code:micProcessorCode,TurnLatency})');

for(const sampleRate of [44100,48000]){
  for(const packetMs of [20,40,100]){
    test('PCM16 at '+sampleRate+' Hz, '+packetMs+' ms per packet',()=>{
      const packets=[],processors={};
      const ctx={sampleRate,AudioWorkletProcessor:class {
        constructor(){this.port={postMessage:p=>packets.push(p)};}
      },registerProcessor:(key,cls)=>processors[key]=cls};
      vm.runInNewContext(code,ctx);
      const mic=new processors['qwen-mic']({processorOptions:{packetMs}});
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
