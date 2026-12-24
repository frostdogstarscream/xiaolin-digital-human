'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const {probe}=require('./rtc_h264_capabilities.cjs');
async function testProbe(bad){
    let closed=false;
    class Peer {
        addTransceiver(kind,options) {
            assert.equal(kind,'video');assert.equal(options.direction,'recvonly');
        }
        async createOffer(){
            if(bad)throw Error('offer failed');
            return {sdp:['v=0','a=rtpmap:100 H264/90000','a=fmtp:100 packetization-mode=1;profile-level-id=4D001f;level-asymmetry-allowed=1',
              'a=rtpmap:102 VP8/90000','a=fmtp:102 packetization-mode=1;profile-level-id=64001f',
              'a=rtpmap:103 H264/90000','a=fmtp:103 profile-level-id=42001f;packetization-mode=0',
              'a=rtpmap:104 H264/90000','a=fmtp:104 profile-level-id=foobar;packetization-mode=1',
              'a=rtpmap:106 H264/90000','a=fmtp:106 profile-level-id=42001f;packetization-mode=1;packetization-mode=0',
              'a=ice-ufrag:omit'].join('\r\n')};
        }
        close(){closed=true;}
    }
    const context=vm.createContext({RTCPeerConnection:Peer,
      RTCRtpReceiver:{getCapabilities:()=>({codecs:[
        {mimeType:'video/H264',sdpFmtpLine:'packetization-mode=1;profile-level-id=42001f'},
        {mimeType:'video/h264',sdpFmtpLine:''},
        {mimeType:'video/VP8',sdpFmtpLine:'packetization-mode=1;profile-level-id=64001f'}]})}});
    try{return await vm.runInContext('('+probe.toString()+')()',context);}
    finally{assert.equal(closed,true);}
}
test('only negotiated format fields from explicit mode one H264',async()=>{
    const result=JSON.parse(JSON.stringify(await testProbe(false)));
    assert.deepEqual(result,{mode:1,capable:[{profile:'42001f',asymmetry:false}],
        offered:[{profile:'4d001f',asymmetry:true}]});
});
test('unstarted receiver closes if createOffer fails',()=>assert.rejects(testProbe(true),/offer failed/));
