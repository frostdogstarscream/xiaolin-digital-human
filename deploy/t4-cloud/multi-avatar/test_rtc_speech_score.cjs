'use strict';

const {test} = require('node:test');
const assert = require('node:assert/strict');
const {speechScore} = require('./rtc_speech_score.cjs');
const {install} = require('./rtc_speech_tap.cjs');

function fixture() {
  let seed = 15;
  // No phrase data in the test. Nonperiodic input catches sample drift.
  const ref = Array.from({length: 12293}, () => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 0x100000000 - 0.5;
  });
  return {ref, x: Float32Array.from(ref.flatMap(x => [x,x,x,x]))};
}

test('all phases retain exact times, including the fractional repetition boundary', () => {
  const {ref, x} = fixture();
  const y = new Float32Array(4 * x.length + 4);
  for (let i = 0; i < 4; i++) y.set(x, i * (x.length + 1));
  const {speech, active} = speechScore(ref, y, 4);
  assert.equal(active.length, 53);
  speech.forEach((row, i) => {
    assert.equal(row.length, active.length);
    assert.ok(row.every(([offset, score]) => offset === i && score === 1000));
  });
});

test('missing edges, internal gaps and muted repeats never disappear from the denominator', () => {
  const {ref, x} = fixture();
  const y = new Float32Array(3 * x.length);
  y.set(x, 0);
  y.set(x, x.length);
  y.fill(0, 0, 280 * 16);
  y.fill(0, 2080 * 16, x.length);
  y.fill(0, x.length + 960 * 16, x.length + 1120 * 16);
  const {speech,active} = speechScore(ref, y, 3);
  const missing = row => active.filter((_,i) => !row[i]);
  assert.deepEqual(missing(speech[0]), [120,160,200,240,2080,2120,2160,2200]);
  assert.deepEqual(missing(speech[1]), [960,1000,1040,1080]);
  assert.deepEqual(missing(speech[2]), active);
});

test('time expansion between windows does not replace content', () => {
  const {ref, x} = fixture();
  const y = new Float32Array(x.length + 4800);
  y.set(x.subarray(0, 16000));
  y.set(x.subarray(16000), 20800);
  const {active,speech: [row]} = speechScore(ref, y, 1);
  active.forEach((ms,i) => assert.deepEqual(row[i], [ms < 1000 ? 0 : 4800, 1000]));
});

test('weak energy, invalid dimensions and out of scope trials fail closed', async () => {
  const {ref,x} = fixture();
  assert.ok(speechScore(ref, x.map(a => a * .1), 1).speech[0].every(v => v === null));
  assert.throws(() => speechScore(ref, x, 7));
  assert.throws(() => speechScore([], x, 1));
  assert.throws(() => speechScore(ref, new Float32Array(400001), 1));
  assert.throws(() => speechScore(ref.map(() => 0), x, 1));
  x[3] = NaN;
  assert.throws(() => speechScore(ref, x, 1));
  await assert.rejects(install(null, 4), /six opportunities/);
});
