'use strict';
const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');
const {sampleRender} = require('./render_receiver.cjs');

test('sample only the active full-resolution stream without retaining pixels', async () => {
  const video = {videoWidth:1080, videoHeight:1920, paused:false, readyState:4};
  const streams = [
    {type:'inbound-rtp', kind:'audio', estimatedPlayoutTimestamp:1022},
    {type:'inbound-rtp', kind:'video', estimatedPlayoutTimestamp:1000, framesPerSecond:50}
  ];
  const pc = {connectionState:'connected', getStats:async()=>streams};
  const window = {qwenDemo:{pc}};
  const data = new Uint8ClampedArray(384*384*4);
  const canvas = {getContext:()=>({
    drawImage(...args){assert.deepEqual(args,[video,348,300,384,384,0,0,384,384]);},
    getImageData:()=>({data})
  })};
  const document = {querySelector:()=>video, createElement:()=>canvas};
  let sample;
  vm.runInNewContext('('+sampleRender.toString()+')()', {
    window, document, setInterval(callback,ms){assert.equal(ms,1000);sample=callback;}
  });
  const stats = window.renderSamples;
  video.videoWidth=720;
  await sample();
  video.videoWidth=1080;
  assert.equal(stats.edges.length,0);
  await sample();
  assert.deepEqual([...stats.edges],[0]);
  assert.deepEqual([...stats.fps],[50]);
  assert.deepEqual([...stats.avMs],[22]);
  streams[0].estimatedPlayoutTimestamp=undefined;
  for (let i=0; i<data.length; i+=4) data[i+1]=(i/4)%2;
  await sample();
  assert.deepEqual([...stats.edges],[0,4]);
  assert.deepEqual([...stats.avMs],[22]);
  const old = sample();
  window.qwenDemo.pc={...pc};
  await old;
  assert.equal(stats.edges.length,2);
  assert.equal(stats.errors,0);
  assert.deepEqual(Object.keys(stats).sort(),['avMs','edges','errors','fps']);
});
