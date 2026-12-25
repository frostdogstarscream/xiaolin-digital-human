'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {validate}=require('./rtc_route_lab.cjs');

const server=kind=>({username:'local',credential:'ephemeral',urls:'turn:127.0.0.1:27912?transport='+kind});

test('every TURN transport is explicit and local',()=>{
  const udp=server('udp'),tcp=server('tcp');
  validate({action:'choose',udp,tcp});
  for(const bad of [null,tcp,{...udp,urls:'turn:192.0.2.2:27912?transport=udp'},
    {...udp,urls:'turn:127.0.0.1:0001?transport=udp'}]){
    assert.throws(()=>validate({action:'choose',udp:bad,tcp}));
  }
  assert.throws(()=>validate({action:'choose',udp,tcp:udp}));
});

test('probing is limited to an ephemeral loopback socket',()=>{
  for(const stun of [null,1024,65535])validate({action:'probe',udp:server('udp'),stun});
  for(const stun of [undefined,'2048',-1,0,1023,65536,1234.1])
    assert.throws(()=>validate({action:'probe',udp:server('udp'),stun}));
});

test('both media sections must target the same local candidate',()=>{
  const line='a=candidate:ab 1 udp 3012 127.0.0.1 32500 typ host\r\n';
  validate({action:'answer',sdp:line+line});
  for(const bad of ['',line.replace('127.0.0.1','::1'),line.replace('127.0.0.1','192.0.2.7'),
    line.replace('32500','32501'),line.replace('host','relay'),line.replace('udp','tcp')])
    assert.throws(()=>validate({action:'answer',sdp:line+bad}));
  for(const port of ['20','0','90000']){
    const altered=line.replace('32500',port);
    assert.throws(()=>validate({action:'answer',sdp:altered+altered}));
  }
});

const {drive}=require('./rtc_route_lab.cjs');

function sample(){
  return new Map([
    ['transport',{type:'transport',selectedCandidatePairId:'selected',dtlsState:'connected'}],
    ['selected',{id:'selected',localCandidateId:'sender',remoteCandidateId:'receiver',state:'succeeded',nominated:true}],
    ['sender',{candidateType:'relay',protocol:'udp',relayProtocol:'tcp'}],
    ['receiver',{address:'127.0.0.1'}],
    ['a',{type:'inbound-rtp',kind:'audio',packetsReceived:48,codecId:'aac'}],
    ['v',{type:'inbound-rtp',kind:'video',packetsReceived:720,codecId:'avc'}],
    ['aac',{mimeType:'audio/opus'}],['avc',{mimeType:'video/H264'}]
  ])
}

test('first read distinguishes transport, pair and each inbound stream, without another read',async t=>{
  let reads=0;
  global.window={mark:{start:0,frames:3},pc:null};
  t.after(()=>{delete global.window});
  assert.deepEqual(await drive({action:'read'}),{error:'sample',code:'peer'});
  for(const [name,code] of Object.entries({transport:'transport',selected:'pair',sender:'local',
      receiver:'remote',a:'audio_none',v:'video_none',ua:'audio_many',uv:'video_many',reject:'stats'})){
    const data=sample();
    if(name.startsWith('u'))data.set('unknown',data.get(name.slice(1)));
    else data.delete(name);
    window.pc={getStats:async()=>{
      reads++;
      if(name==='reject')throw Error('sample text to discard');
      return data
    }};
    assert.deepEqual(await drive({action:'read'}),{error:'sample',code});
  }
  assert.equal(reads,9)
});

test('normal receiver telemetry remains intact, including route changes',async t=>{
  const data=sample();
  global.window={mark:{start:0,frames:4},pc:{getStats:async()=>data,connectionState:'connected',iceConnectionState:'completed'}};
  t.after(()=>{delete global.window});
  let s=await drive({action:'read'});
  assert.equal(s.video.codec,'video/H264');
  assert.equal(s.audio.received,48);
  assert.equal(s.relay,'tcp');
  assert.equal(s.samePair,true);
  assert.equal(s.connected,true);
  data.get('selected').id='new';
  assert.equal((await drive({action:'read'})).samePair,false);
});
