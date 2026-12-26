'use strict';

// Local calibration only. Never send these test markers to a live session.
const {speechScore} = require('./rtc_speech_score.cjs');

const PERIOD = 49172, LEAD = 4480, LENGTH = 1280, COUNT = 6;
const length = COUNT * PERIOD + LEAD;
function marker(index) {
  // Independent, repeatable non-musical noise, limited to 80 ms. Each chip
  // spans four input samples. Fade the first and last 5 ms.
  let seed = (index+1) * 334243;
  return Float32Array.from({length:LENGTH/4}, (_, i) => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    const gain = Math.min(1, i/20, (LENGTH/4-1-i)/20);
    return (seed / 0x100000000 - 0.5) * 0.16 * gain;
  });
}

function flaggedTrain(x) {
  if (!(x instanceof Float32Array) || x.length !== PERIOD ||
      !x.every(v => Number.isFinite(v) && Math.abs(v) <= 1) ||
      x.subarray(PERIOD-LEAD, PERIOD-LEAD+LENGTH).some(v => v !== 0))
    throw Error('expected 16 kHz calibration phrase with silent guard');
  const output = new Float32Array(length);
  for (let i=0; i<COUNT; ++i) output.set(x, LEAD+i*PERIOD);
  for (let i=0; i<=COUNT; ++i) {
    const tag = marker(i);
    for (let k=0; k<LENGTH; ++k) output[i*PERIOD+k] = tag[k>>2];
  }
  return output;
}

function locate(output) {
  // Check every sample phase. Divide by local power, so a louder phrase is
  // not evidence of a marker. Retain multiple clusters, never just the best.
  const n = output.length;
  const wave = new Float32Array(n);
  const power = new Float64Array(n+4);
  for (let i=0; i+4<=n; ++i) {
    const v = (output[i]+output[i+1]+output[i+2]+output[i+3])/4;
    wave[i] = v;
    power[i+4] = power[i]+v*v;
  }
  return Array.from({length:COUNT+1}, (_,index) => {
    const tag = marker(index);
    const norm = tag.reduce((a,v) => a+v*v, 0);
    const peaks = [];
    for (let i=0; i+LENGTH<=n; ++i) {
      const energy = power[i+LENGTH]-power[i];
      if (energy < norm/16 || energy > norm*16) continue;
      let dot = 0;
      for (let j=0; j<tag.length; ++j) dot += tag[j]*wave[i+4*j];
      if (dot < 0.65*Math.sqrt(norm*energy)) continue;
      const score = Math.min(1000, Math.round(1000*dot/Math.sqrt(norm*energy)));
      const last = peaks.at(-1);
      if (!last || i-last.at >= LENGTH/2) peaks.push({at:i, score});
      else if (score > last.score) Object.assign(last, {at:i, score});
      if (peaks.length > 1) return {status:'duplicate'};
    }
    return peaks.length ? {status:'found',...peaks[0]} : {status:'missing'};
  });
}

function scoreTagged(reference, output) {
  if (!(output instanceof Float32Array) || output.length > 25*16000 ||
      !output.every(Number.isFinite)) throw Error('unexpected track');
  // Require the same set of reference opportunities for rejected rows too.
  const {active} = speechScore(reference, new Float32Array(0), 1);
  const tags = locate(output);
  let previous = -LENGTH, ordered = true;
  for (const tag of tags) {
    if (tag.status !== 'found') continue;
    if (tag.at < previous+LENGTH) ordered = false;
    previous = tag.at;
  }
  const phrases = tags.slice(0,-1).map((left, i) => {
    const right = tags[i+1];
    const row = {cycle:i+1, opportunities:active.length};
    const reject = reason => ({...row, reason, unknown:active.length, matched:0, unmatched:0});
    if (!ordered) return reject('order');
    if (left.status !== 'found' || right.status !== 'found') return reject('boundary');
    const span = right.at-left.at;
    if (4*Math.abs(span - PERIOD) > PERIOD) return reject('span');
    const start = left.at+LENGTH;
    const cut = output.subarray(start, right.at);
    const {speech:[scores]} = speechScore(reference, cut, 1);
    const matched = scores.filter(Boolean).length;
    return {...row, reason:'scored', matched, unmatched:scores.length-matched, unknown:0,
      head:scores.slice(0,4).filter(Boolean).length, tail:scores.slice(-4).filter(Boolean).length,
      // Report offsets relative to the global position of this phrase.
      scores:scores.map(p => p && [p[0]+start-LEAD-i*PERIOD,p[1]])};
  });
  return {active,tags,phrases};
}

module.exports = {flaggedTrain,scoreTagged,PERIOD,LEAD,LENGTH};
