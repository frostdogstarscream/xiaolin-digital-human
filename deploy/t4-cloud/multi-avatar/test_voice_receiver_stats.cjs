'use strict';
const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');
const {sampleReceiver} = require('./voice_receiver_stats.cjs');

test('measure only deltas on the same connected inbound streams', async () => {
  const stream = (kind,id) => ({
    type:'inbound-rtp', kind, id, jitterBufferEmittedCount:10,
    jitterBufferDelay:1, jitter:0.014, concealedSamples:5
  });
  let audio=stream('audio','a'), video=stream('video','v'), sample;
  const pc={connectionState:'connected',getStats:async()=>[audio,video]};
  const window={qwenDemo:{pc}};
  vm.runInNewContext('('+sampleReceiver.toString()+')()', {
    window, setInterval(callback,ms){assert.equal(ms,2000);sample=callback;}
  });
  await sample();
  assert.equal(window.trialJitter.length,0);
  audio={...audio,jitterBufferEmittedCount:30,jitterBufferDelay:1.4,concealedSamples:8};
  video={...video,jitterBufferEmittedCount:20,jitterBufferDelay:1.9};
  await sample();
  assert.deepEqual([...window.trialJitter[0]],[20,90,14,14,3,null]);
  await sample();
  assert.deepEqual([...window.trialJitter[1]],[null,null,14,14,0,null]);
  audio=stream('audio','a2');
  await sample();
  window.qwenDemo.pc={...pc};
  await sample();
  pc.connectionState='disconnected';
  window.qwenDemo.pc=pc;
  await sample();
  pc.connectionState='connected';
  await sample();
  assert.equal(window.trialJitter.length,2);
  assert.equal(window.trialStatsErrors,0);
});
