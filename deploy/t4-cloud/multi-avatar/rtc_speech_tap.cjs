'use strict';

const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {createHash} = require('node:crypto');
const {speechScore} = require('./rtc_speech_score.cjs');

function reference() {
  const raw = readFileSync(join(__dirname, 'year.pcm'));
  if (raw.length !== 98344 || createHash('sha256').update(raw).digest('hex') !==
      'e225caad1e191c604f15eeee6508c549d7dcf116ee9466e8859c1fbb7c624fba')
    throw Error('unknown calibration');
  return Array.from({length: 12293}, (_, i) => {
    const p = 8 * i;
    return (raw.readInt16LE(p) + raw.readInt16LE(p + 2) +
            raw.readInt16LE(p + 4) + raw.readInt16LE(p + 6)) / 131072;
  });
}

function setup({ref, cycles}) {
  if (location.href !== 'about:blank' || window.speechTap || !window.MediaStreamTrackProcessor)
    throw Error('unsupported offline receiver');
  const audio = new Float32Array(25 * 16000);
  let frames = 0, reads = 0, flag = 0, stamp = null, first = null;
  let early = 0, late = 0, longestUs = 0, pending, reader, frozen = false;
  function attach({track, receiver}) {
    if (track.kind !== 'audio') return;
    if (reader || track !== receiver.track || !window.pc.getReceivers().includes(receiver))
      throw Error('unexpected audio track');
    reader = new MediaStreamTrackProcessor({track, maxBufferSize: 80}).readable.getReader();
    const block = new Float32Array(480);
    pending = (async () => {
      for (;;) {
        const {value: part, done} = await reader.read();
        if (done) break;
        try {
          if (part.sampleRate !== 48000 || part.numberOfFrames !== 480 ||
              part.numberOfChannels !== 1 || !Number.isSafeInteger(part.timestamp) ||
              frames + 160 > audio.length) throw Error('unexpected decoded format');
          part.copyTo(block, {planeIndex: 0, format: 'f32-planar'});
          if (first === null) first = part.timestamp;
          if (stamp !== null) {
            const dt = part.timestamp - stamp;
            if (dt < 5000) early++;
            if (dt > 15000) late++;
            longestUs = Math.max(longestUs, dt);
          }
          stamp = part.timestamp;
          for (let i = 0; i < 480; i += 3) {
            let sum = 0;
            for (let k = i; k < i + 3; k++) sum += block[k];
            audio[frames++] = sum / 3;
          }
          reads++;
        } finally {
          part.close();
        }
      }
    })().catch(() => { flag = 1; }).finally(() => block.fill(0));
  }
  async function freeze() {
    if (!reader || frozen) throw Error('no incoming audio');
    await reader.cancel();
    await pending;
    if (flag || reads === 0) throw Error('capture failed');
    frozen = true;
  }
  function finish() {
    try {
      if (!frozen) throw Error('capture still live');
      const spanUs = stamp - first;
      const scores = window.speechScore(ref, audio.subarray(0, frames), cycles);
      return {...scores, reads, spanUs, early, late, longestUs};
    } finally {
      audio.fill(0);
      ref.fill(0);
      delete window.speechTap;
      delete window.speechScore;
    }
  }
  window.speechTap = {attach, freeze, finish};
}

async function install(page, cycles = 6) {
  if (cycles !== 6) throw Error('requires six opportunities');
  const ref = reference();
  await page.addScriptTag({content: 'window.speechScore=' + speechScore.toString()});
  await page.evaluate(setup, {ref, cycles});
}
module.exports = {install, reference};
