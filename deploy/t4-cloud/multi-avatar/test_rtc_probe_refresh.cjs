'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const {exerciseRefresh}=require('./rtc_probe_refresh.cjs');
const {endpoint}=require('../../../avatar-2d/experiments/qwen-realtime-v2/rtc_path_proof.js');

const origin='https://127.0.0.1:6445';
async function harness(scenario,source=origin){
  let tick=0,count=0;
  const id='not-for-export';
  const target='127.0.0.1';
  const report=new Map([
    [id,{type:'transport',id,dtlsState:'connected',selectedCandidatePairId:'p'}],
    ['p',{localCandidateId:'l',remoteCandidateId:'r',nominated:true,state:'in-progress',
      bytesSent:15,bytesReceived:25}],
    ['l',{candidateType:'host',protocol:'udp'}],
    ['r',{candidateType:'host',protocol:'udp',address:target,port:30111}],
  ]);
  class Base extends EventTarget{
    constructor(){super();this.connectionState='connected';}
    getConfiguration(){return {iceTransportPolicy:'all',iceServers:[{urls:'stun:loopback'}]};}
    getTransceivers(){return [];}
    async setLocalDescription(){}
    async setRemoteDescription(){}
    async getStats(){count++;return report;}
    close(){this.connectionState='closed';}
  }
  const window={RTCPeerConnection:Base,qwenDemo:{ready:true,listening:true,wakeState:'waiting',
    pc:{connectionState:'connected'},pathProof:{}}};
  window.top=window;
  const page={addInitScript({content}){
    vm.runInNewContext(content,{location:{origin:source},window,performance:{now:()=>++tick},
      document:{hidden:false},DOMException});
  },goto(){throw Error('navigation');},waitForFunction(){},evaluate(){}};
  await exerciseRefresh(page,scenario);
  return {window,page,report,count:()=>count};
}

test('a fixed arm and an isolated page are required',async()=>{
  for(const scenario of ['B-stay','A-direct();','proof-direct',null])
    await assert.rejects(harness(scenario),/Unknown refresh trial/);
  const {window,page}=await harness('A-direct','https://127.0.0.1:6444');
  assert.equal(window.trialEvents,undefined);
  await assert.rejects(page.goto('https://127.0.0.1:6444/'),/Unapproved/);
});

test('observe the exact same data report without a second native call, endpoint or ticket',async()=>{
  for(const arm of ['A','B']){
    const {window,report,count}=await harness(arm+'-direct');
    const client={endpoint,watch:({refresh,observe})=>({refresh,observe})};
    window.AvatarPathProof=client;
    assert.throws(()=>client.watch({receipt:true}),/Conflicting/);
    const watch=client.watch({});
    assert.equal(watch.refresh,arm==='B');
    const pc=new window.RTCPeerConnection();
    await pc.setLocalDescription();
    await pc.setRemoteDescription({sdp:'m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n'+
      'a=candidate:1 1 udp 111 127.0.0.1 30111 typ host\r\n'});
    const event=window.trialEvents[0];
    assert.equal(event.refresh,arm==='B');
    assert.equal(count(),0);
    assert.equal(await pc.getStats(),report);
    assert.equal(count(),1);
    assert.equal(event.twoWay,false);
    assert.equal(event.reads[0].state,'in-progress');
    assert.ok(event.reads[0].peer&&event.reads[0].kind&&event.reads[0].same);
    report.get('p').state='succeeded';
    await pc.getStats();
    assert.equal(event.twoWay,true);
    assert.equal(event.reads[1].state,'succeeded');
    report.get('not-for-export').id='different';
    report.get('r').port=12345;
    report.get('p').bytesSent=0;
    await pc.getStats();
    assert.equal(event.reads[2].same,false);
    assert.equal(event.reads[2].peer,false);
    assert.equal(event.reads[2].tx,0);
    assert.equal(count(),3);
    assert.doesNotMatch(JSON.stringify(event),/not-for-export|127\.0|30111|12345|different/);
    pc.close();
    watch.observe({tier:0,ok:false,reason:'unverified'});
    assert.equal(event.accepted,false);
    assert.equal(event.reason,'unverified');
  }
});
