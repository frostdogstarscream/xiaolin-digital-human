'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const {allowAfterCheck,sampleCodec}=require('./rtc_main_client.cjs');
const {eligible}=require('./rtc_main_decode.cjs');

const hash='b'.repeat(64);
function proof(){
  const run={mode:'realtime',elapsedMs:4987,frames:250,wrong:0,p95Ms:11,maxMs:42,late:2};
  return {sha256:hash,browser:'demo',width:1080,height:1920,fps:50,codec:'avc1.4d402a',
    rounds:[{...run,mode:'capacity',elapsedMs:1780},{...run},{...run}]};
}
test('decode receipt must match the fixture, all rounds and the browser',async()=>{
  const p={goto:u=>u};
  assert.throws(()=>allowAfterCheck(p,proof(),hash,'different'));
  assert.throws(()=>allowAfterCheck(p,proof(),'bad','demo'));
  allowAfterCheck(p,proof(),hash,'demo');
  assert.equal(p.goto('https://127.0.0.1:6445/?rtc_route=tcp'),
    'https://127.0.0.1:6445/?rtc_route=tcp&rtc_main=verified');
  assert.throws(()=>p.goto('https://127.0.0.1:6444/'));
  for(const [k,v] of [['late',3],['frames',249],['wrong',1],['elapsedMs',5300],['p95Ms',21],['maxMs',101]]){
    const r=proof();
    r.rounds[2][k]=v;
    assert.equal(eligible(r,hash),false);
  }
});
test('only selected H264 with exact payload and RTX binding is reported',async()=>{
  const lines=['v=0','m=video 9 UDP/TLS/RTP/SAVPF 120 121','a=fmtp:120 packetization-mode=1;profile-level-id=4d002a',
    'a=rtpmap:121 rtx/90000','a=fmtp:121 apt=120','a=candidate:private'];
  const codec={mimeType:'video/H264',payloadType:120,sdpFmtpLine:'profile-level-id=4d001f;packetization-mode=1'};
  const track={type:'inbound-rtp',kind:'video',framesDecoded:101,codecId:'v',decoderImplementation:'FFmpeg'};
  const pc={currentRemoteDescription:{sdp:lines.join('\r\n')},connectionState:'connected',
    getStats:async()=>new Map([['v',codec],['t',track]])};
  const get=()=>vm.runInNewContext('('+sampleCodec.toString()+')()',{window:{qwenDemo:{pc}}});
  const result=await get();
  assert.equal(result.pt,120);
  assert.equal(result.decoder,'FFmpeg');
  assert.equal(result.answer,'4d002a');
  assert.equal(result.received,'4d001f');
  assert.equal(result.repaired,true);
  assert.ok(!JSON.stringify(result).includes('private'));
  pc.currentRemoteDescription.sdp=lines.join('\r\n').replace('apt=120','apt=119');
  assert.equal((await get()).repaired,false);
  codec.payloadType=122;
  assert.equal(await get(),null);
});
