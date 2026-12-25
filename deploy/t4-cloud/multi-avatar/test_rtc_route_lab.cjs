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
