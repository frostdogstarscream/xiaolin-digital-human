'use strict';
const assert=require('node:assert/strict');
const test=require('node:test');
const {snapshot,guard,measure}=require('./rtc_standby_client.cjs');

const key='0123456789ab';
function idle(active=false){
  return {release_id:key,video_fps:50,render_error:null,provider_connected:false,
    session_present:active,rtc_connected:active,standby_fixture:{version:1,model:0,external:0}};
}

test('require correct arm, health, no provider and zero attempts',()=>{
  guard(idle(),key,false);
  guard(idle(true),key,true);
  for(const change of [{video_fps:25},{release_id:'abcdef'},{render_error:'bad'},{provider_connected:true},
    {session_present:true},{rtc_connected:true},{standby_fixture:undefined},
    {standby_fixture:{model:false,external:0,version:1}},{standby_fixture:{model:1,external:0,version:1}}]){
    assert.throws(()=>guard({...idle(),...change},key,false));
  }
});

test('does not navigate if the server is unguarded',async()=>{
  let pages=0;
  await assert.rejects(measure({key,browser:{newPage:()=>++pages},health:async()=>({})}));
  assert.equal(pages,0);
});

test('never exports endpoints or session identifiers and checks actual nominated route',async()=>{
  const host='192.0.2.4';
  const pair={state:'succeeded',nominated:true,bytesSent:999,bytesReceived:888,
    localCandidateId:'left',remoteCandidateId:'right'};
  const local={candidateType:'prflx',protocol:'udp'};
  const remote={candidateType:'host',address:host,protocol:'udp'};
  const report=new Map([['tx',{type:'transport',dtlsState:'connected',selectedCandidatePairId:'id-secret'}],
    ['id-secret',pair],['left',local],['right',remote],
    ['a',{type:'inbound-rtp',kind:'audio',bytesReceived:99,codecId:'opus'}],
    ['v',{type:'inbound-rtp',kind:'video',bytesReceived:100,codecId:'h264',totalFreezesDuration:0.45}],
    ['h264',{mimeType:'video/H264'}],['opus',{mimeType:'audio/opus'}]]);
  const pc={getStats:async()=>report,getConfiguration:()=>({iceServers:[]}),connectionState:'connected'};
  global.window={qwenDemo:{pc,ready:true,listening:true,mic:true,wakeState:'waiting',ws:{readyState:1}}};
  global.document={querySelector:()=>({videoWidth:1080,videoHeight:1920})};
  try{
    const direct=await snapshot(host);
    assert.equal(direct.route,'direct');
    assert.equal(direct.connected,true);
    assert.equal(direct.video.freezeMs,450);
    assert.equal(direct.audio.codec,'audio/opus');
    assert.equal(direct.idle,true);
    assert.equal(direct.endpoint,true);
    assert.equal((await snapshot('192.0.2.5')).endpoint,false);
    for(const proto of ['udp','tcp']){
      Object.assign(local,{candidateType:'relay',relayProtocol:proto,url:'turn:'+host+':3478?transport='+proto});
      const relay=await snapshot(host);
      assert.equal(relay.route,proto);
      assert.equal(relay.endpoint,true);
      assert.doesNotMatch(JSON.stringify(relay),/192\.0|3478|id-secret/);
      local.url='turn:'+host+':3478?transport=bad';
      assert.equal((await snapshot(host)).endpoint,false);
    }
    pair.nominated=false;
    assert.equal((await snapshot(host)).connected,false);
    pair.nominated=true;
    report.set('tx2',report.get('tx'));
    assert.equal((await snapshot(host)).connected,false);
  }finally{delete global.window;delete global.document;}
});

test('closes a failed navigation without printing page data',async()=>{
  let closed=0;
  const page={on(){},async route(){},async addInitScript(){},async close(){closed++;},
    async goto(){throw Error('page details');},async evaluate(){throw Error('not ready');}};
  const r=await measure({key,browser:{newPage:async()=>page,version:()=>'1'},health:async()=>idle(),
    install:async()=>{},instrument:async()=>{}});
  assert.equal(closed,1);
  assert.equal(r.stage,'navigation');
  assert.doesNotMatch(JSON.stringify(r),/page details/);
});
