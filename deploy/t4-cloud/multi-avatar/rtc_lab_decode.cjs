'use strict';
// Isolated helpers for the local card. The live application is never loaded.
const {check,eligible}=require('./rtc_main_decode.cjs');
const {sampleCodec}=require('./rtc_main_client.cjs');
const HASH='349d492ce42352e408cf1038d64a1646c8c6b0ad07fde6d8118eba18199ebd4d';

async function qualify(browser,fixture) {
  const fs=require('node:fs');
  const path=require('node:path');
  const crypto=require('node:crypto');
  const stat=fs.lstatSync(fixture);
  if(!stat.isFile()||stat.size!==5650653||path.basename(fixture)!=='fixture.json'||
      crypto.createHash('sha256').update(fs.readFileSync(fixture)).digest('hex')!==HASH)
    throw Error('Bad decoder card');
  const proof=await check(browser,fixture);
  return {proof,verified:proof.browser===browser.version()&&eligible(proof,HASH)};
}

async function readCodec(page) {
  // Adapt only the in-memory test peer to the existing read-only observer.
  await page.evaluate(()=>{window.qwenDemo={pc:window.pc};});
  try{return await page.evaluate(sampleCodec);}
  finally{await page.evaluate(()=>{delete window.qwenDemo;});}
}

// Serialized by Playwright. Keep stats ids and SSRC entirely in this page.
// If anything changes, latch the failure until the peer is destroyed.
function streamGuard(track,codec,unique) {
  const state=window.cardStreams??=Object.create(null);
  const first=state[track.kind]??={id:track.id,ssrc:track.ssrc,pt:codec?.payloadType,valid:true};
  first.valid=first.valid&&unique&&typeof track.id==='string'&&Number.isInteger(track.ssrc)&&
    Number.isInteger(codec?.payloadType)&&first.id===track.id&&first.ssrc===track.ssrc&&
    first.pt===codec.payloadType;
  return {sameStream:first.valid,pt:codec?.payloadType,clockRate:codec?.clockRate};
}
module.exports={qualify,readCodec,streamGuard};
