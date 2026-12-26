'use strict';
// Only for the next, separately pinned browser bundle. Never edit a historical
// receiver or wrap RTCPeerConnection.getStats. One report feeds both outputs.
function detail(count,tx,pair,local,remote,state,ice) {
  const known=(value,allowed)=>value==null?'missing':allowed.includes(value)?value:'other';
  const traffic=value=>Number.isFinite(value)&&value>=0?(value>0?'positive':'zero'):'missing';
  const protocol=value=>known(value,['udp','tcp']);
  return {
    transports:count,
    dtls:known(tx?.dtlsState,['new','connecting','connected','closed','failed']),
    nominated:typeof pair?.nominated==='boolean'?pair.nominated:null,
    pair:known(pair?.state,['frozen','waiting','in-progress','failed','succeeded']),
    sent:traffic(pair?.bytesSent),
    received:traffic(pair?.bytesReceived),
    peer:known(state,['new','connecting','connected','disconnected','failed','closed']),
    ice:known(ice,['new','checking','connected','completed','disconnected','failed','closed']),
    local:protocol(local?.protocol),
    remote:protocol(remote?.protocol)
  };
}

function causes(d) {
  // The peer connection (not ICE state alone) is part of the original decision.
  const expected={transports:1,dtls:'connected',nominated:true,pair:'succeeded',
    sent:'positive',received:'positive',peer:'connected',local:'udp',remote:'udp'};
  return Object.keys(expected).filter(k=>d?.[k]!==expected[k]);
}

function diagnosticCopy(source) {
  const begin='async function snapshot(host){',end='    route,endpoint,serverMatch:';
  const once=(text,needle,replacement)=>{
    if(!text.includes(needle)||text.indexOf(needle)!==text.lastIndexOf(needle))
      throw Error('Unexpected snapshot source');
    return text.replace(needle,()=>replacement);
  };
  let s=source.replace(/\r\n/g,'\n');
  const signature=`    connected:!!(tx.length===1&&tr.dtlsState==='connected'&&pair?.nominated===true&&
      pair.state==='succeeded'&&pair.bytesSent>0&&pair.bytesReceived>0&&
      pc.connectionState==='connected'&&l?.protocol==='udp'&&r?.protocol==='udp'),`;
  s=once(s,begin,begin+'\n  '+detail.toString());
  // Capture the same peer state once even when a close event is pending.
  s=once(s,signature+'\n'+end,
    signature.replace("pc.connectionState===","peerState===")+
    '\n    connection:detail(tx.length,tr,pair,l,r,peerState,pc.iceConnectionState),\n'+end);
  s=once(s,'  return {\n    counters:window.standbyCounters,',
    '  const peerState=pc.connectionState;\n  return {\n    counters:window.standbyCounters,');
  return s;
}

function loadSnapshot() {
  const fs=require('node:fs');
  const path=require('node:path');
  const os=require('node:os');
  const text=diagnosticCopy(fs.readFileSync(path.join(__dirname,'rtc_standby_client.cjs'),'utf8'));
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'rtc-diagnostic-'));
  const file=path.join(dir,'check.cjs');
  try {
    fs.writeFileSync(file,text,{flag:'wx'});
    return require(file).snapshot;
  } finally {
    delete require.cache[file];
    if(fs.existsSync(file))fs.unlinkSync(file);
    fs.rmdirSync(dir);
  }
}

module.exports={causes,detail,diagnosticCopy,loadSnapshot};
