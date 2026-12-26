'use strict';
// Only the synthetic, pinned reference may be sent by the isolated test server.
const {createHash} = require('node:crypto');
const {guard, snapshot, silence} = require('./rtc_standby_client.cjs');
const {speechScore} = require('./rtc_speech_score.cjs');

function reference(raw) {
  if (!Buffer.isBuffer(raw) || raw.length !== 98344 ||
      createHash('sha256').update(raw).digest('hex') !==
      'e225caad1e191c604f15eeee6508c549d7dcf116ee9466e8859c1fbb7c624fba')
    throw Error('Unregistered reference');
  return Array.from({length:12293}, (_,i) => {
    const n = 8*i;
    return (raw.readInt16LE(n) + raw.readInt16LE(n+2) +
            raw.readInt16LE(n+4) + raw.readInt16LE(n+6)) / 131072;
  });
}

function select(config, route) {
  if (!['direct','udp','tcp'].includes(route) || !Array.isArray(config?.iceServers))
    throw Error('Missing route policy');
  if (route === 'direct') return config;
  const iceServers = config.iceServers.flatMap(server => {
    const urls = [].concat(server.urls).filter(x =>
      typeof x === 'string' && /^turn:/i.test(x) && x.endsWith('?transport='+route));
    return urls.length ? [{...server, urls}] : [];
  });
  if (!iceServers.length) throw Error('Missing original relay');
  return {...config, iceServers, iceTransportPolicy:'relay'};
}

function install(route, choose) {
  if (location.origin !== 'https://127.0.0.1:6445' || window.top !== window) return;
  const Peer = window.RTCPeerConnection;
  window.trialPeers = 0;
  window.RTCPeerConnection = class extends Peer {
    constructor(config) {
      super(choose(config, route));
      window.trialPeers++;
    }
  };
}

async function begin(key) {
  if (location.origin !== 'https://127.0.0.1:6445' || !/^[0-9a-f]{12}$/.test(key) ||
      window.captureCard || window.trialPeers !== 1 || !window.MediaStreamTrackProcessor)
    throw Error('Unexpected receiver');
  const q = window.qwenDemo, pc = q.pc, ws = q.ws;
  const waiting = () => q.pc === pc && q.ws === ws && ws.readyState === 1 &&
    !document.hidden && q.ready && q.listening && q.wakeState === 'waiting' && !q.provider &&
    pc.connectionState === 'connected' && window.trialPeers === 1;
  const audio = pc.getReceivers().filter(r => r.track.kind === 'audio' && r.track.readyState === 'live');
  if (!waiting() || audio.length !== 1) throw Error('Expected one idle connection');
  const track = audio[0].track;
  const reader = new MediaStreamTrackProcessor({track, maxBufferSize:80}).readable.getReader();
  const buffer = new Float32Array(25*16000), block = new Float32Array(480);
  let reads = 0, stamp = null, initial = null, committed = null, early = 0, late = 0;
  let longestUs = 0, warm = 0, failed = false, closed = false;
  const pending = (async () => {
    for (;;) {
      const {value:part, done} = await reader.read();
      if (done) break;
      try {
        if (part.sampleRate !== 48000 || part.numberOfFrames !== 480 ||
            part.numberOfChannels !== 1 || !Number.isSafeInteger(part.timestamp) ||
            (reads + 1)*160 > buffer.length || !waiting()) throw Error('Unexpected playback');
        if (warm < 20) {
          if (++warm === 20) {
            committed = Math.round(performance.now());
            ws.send(JSON.stringify({type:'rtc_calibration', key}));
          }
          continue;
        }
        part.copyTo(block, {planeIndex:0, format:'f32-planar'});
        if (initial === null) initial = part.timestamp;
        if (stamp !== null) {
          const gap = part.timestamp - stamp;
          early += Number(gap < 5000);
          late += Number(gap > 15000);
          longestUs = Math.max(longestUs, gap);
        }
        stamp = part.timestamp;
        for (let i = 0; i < 160; ++i) {
          const n = 3*i;
          buffer[160*reads+i] = (block[n]+block[n+1]+block[n+2])/3;
        }
        ++reads;
      } finally {part.close();}
    }
  })().catch(() => {failed = true;}).finally(() => block.fill(0));
  window.captureCard = {
    ready() {return failed || (committed !== null && performance.now()-committed >= 21100);},
    async stop() {
      if (closed) throw Error('Finishing twice');
      closed = true;
      const end = Math.round(performance.now());
      await reader.cancel();
      await pending;
      if (!waiting() || !reads || failed || committed === null) throw Error('Lost capture');
      return {start:committed, end};
    },
    score(ref, evaluate) {
      try {
        if (!closed || failed) throw Error('Not stopped');
        return {...evaluate(ref, buffer.subarray(0,160*reads), 6), reads, spanUs:stamp-initial,
                early, late, longestUs};
      } finally {
        buffer.fill(0);
        ref.fill(0);
        delete window.captureCard;
      }
    },
  };
}

function check(h, key, played) {
  guard(h, key, true);
  if (h.wake_listening !== true || h.video_codec?.toUpperCase() !== 'H264' ||
      h.replay?.sent !== +played || h.replay.blocked !== 0 ||
      h.replay.samples !== (played ? 295032 : 0) ||
      (played && (h.same_generation !== true || h.audio_queue !== 0 ||
                  !Number.isSafeInteger(h.replay.enqueue_us) || h.replay.enqueue_us < 0)))
    throw Error('Replay did not match');
}

async function exercise({browser, health, host, route, key, instrument, pcm}) {
  if (!['direct','udp','tcp'].includes(route)) throw Error('Unknown case');
  const ref = reference(pcm);
  const origin = 'https://127.0.0.1:6445';
  guard(await health(), key, false);
  const page = await browser.newPage({ignoreHTTPSErrors:true, viewport:{width:1070,height:800}, deviceScaleFactor:1.2});
  let stage = 'init', errors = 0, refused = 0, initial, result, windowMs, end;
  try {
    page.on('pageerror', () => ++errors);
    await page.route('**/*', req => {
      if (new URL(req.request().url()).origin !== origin) {++refused;return req.abort();}
      return req.continue();
    });
    await page.addInitScript(silence);
    await page.addInitScript({content:'('+install.toString()+')('+JSON.stringify(route)+','+select.toString()+');'});
    await instrument(page, 'basic');
    stage = 'start';
    await page.goto(origin+(route === 'udp' ? '/?rtc_route=udp' : '/'), {waitUntil:'domcontentloaded'});
    await page.waitForFunction(() => window.qwenDemo?.wakeState === 'waiting' &&
      qwenDemo.ready && qwenDemo.mic && qwenDemo.pc?.connectionState === 'connected' &&
      document.querySelector('#avatar')?.videoWidth === 1080, null, {timeout:40000});
    await page.waitForTimeout(2000);
    stage = 'route';
    initial = await page.evaluate(snapshot, host);
    if (!initial.endpoint || !initial.connected || !initial.idle || initial.route !== route)
      throw Error('Unconfirmed route');
    stage = 'guard';
    check(await health(), key, false);
    stage = 'trigger';
    await page.evaluate(begin, key);
    await page.waitForFunction(() => window.captureCard.ready(), null, {timeout:28000, polling:100});
    stage = 'freeze';
    windowMs = await page.evaluate(() => window.captureCard.stop());
    result = await page.evaluate(snapshot, host);
    stage = 'end';
    const final = await health();
    end = {queue:final.audio_queue, sent:final.replay?.sent, samples:final.replay?.samples,
           enqueueUs:final.replay?.enqueue_us, same:final.same_generation};
    check(final, key, true);
    stage = 'score';
    // Only after the measurement window. Never return decoded audio.
    await page.evaluate('window.scoreCard=' + speechScore.toString());
    const decoded = await page.evaluate(reference => {
      try {return window.captureCard.score(reference, window.scoreCard);}
      finally {delete window.scoreCard;}
    }, ref);
    return {stage:'complete', errors, refused, version:browser.version(), initial, report:result,
            windowMs, end, decoded};
  } catch {
    return {stage, errors, refused, version:browser.version(), initial, report:result, windowMs, end};
  } finally {
    ref.fill(0);
    await page.close();
  }
}

module.exports = {reference, select, install, begin, check, exercise};
