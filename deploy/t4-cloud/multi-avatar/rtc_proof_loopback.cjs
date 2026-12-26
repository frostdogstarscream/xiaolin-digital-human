'use strict';
// An isolated page and a real, disposable data channel. No media tracks.
// Parent-only pipe for local negotiation. Only the terminal summary is exported.
const {chromium}=require('playwright');
const lines=require('node:readline').createInterface({input:process.stdin})[Symbol.asyncIterator]();
const emit=x=>process.stdout.write(JSON.stringify(x)+'\n');
const next=async()=>JSON.parse((await lines.next()).value);

async function run({mode,server,refresh}){
  const snapshots=[];
  let closed=0,requests=0,done=0,first,report,trial;
  const native=RTCPeerConnection.prototype.getStats,stop=RTCPeerConnection.prototype.close;
  RTCPeerConnection.prototype.close=function(){closed++;return stop.call(this);};
  RTCPeerConnection.prototype.getStats=async function(){
    const data=await native.call(this);
    const tx=[...data.values()].find(x=>x.type==='transport'&&x.selectedCandidatePairId);
    const p=data.get(tx?.selectedCandidatePairId);
    if(!p)throw Error('no selected pair');
    const changed={...p};
    if(!first)first={...p};
    const i=snapshots.length;
    if(mode!=='natural'&&!i)changed.state='in-progress';
    if(i&&mode==='clock')changed.timestamp=first.timestamp;
    if(i&&mode==='bytes')changed.bytesSent=first.bytesSent-1;
    if(i&&mode==='alias')changed.id='other';
    if(i&&mode==='type')changed.bytesReceived=String(first.bytesReceived);
    const copy=new Map(data);
    copy.set(p.id,changed);
    if(mode==='serial'||mode==='missing'){
      if(!Number.isSafeInteger(tx.selectedCandidatePairChanges))throw Error('no selection count');
      if(i){
        const t={...tx};
        if(mode==='serial')t.selectedCandidatePairChanges+=2;
        else delete t.selectedCandidatePairChanges;
        copy.set(tx.id,t);
      }
    }
    // RTCStatsReport.values() and new Map(report) may materialize
    // different objects for the same record. Compare field values.
    const seen=copy.get(tx.id);
    const modified=seen.selectedCandidatePairChanges!==tx.selectedCandidatePairChanges;
    if(seen.id!==tx.id||seen.selectedCandidatePairId!==tx.selectedCandidatePairId||
       (i&&mode==='serial'&&seen.selectedCandidatePairChanges!==tx.selectedCandidatePairChanges+2)||
       (i&&mode==='missing'&&'selectedCandidatePairChanges' in seen))throw Error('selection fixture');
    snapshots.push({modified,nativeOK:p.state==='succeeded',attemptOK:changed.state==='succeeded',
      delta:Math.round(p.timestamp-first.timestamp),active:p.nominated===true&&
        tx.dtlsState==='connected'&&p.bytesSent>1&&p.bytesReceived>1});
    return mode==='natural'?data:copy;
  };
  const client=window.AvatarPathProof.client(packet=>{
    if(packet.type==='route_check'){
      requests++;
      trial=window.handshake(packet).then(e=>client.answer(e));
    }else if(packet.type==='route_done'){done++;window.donePacket=packet;}
    else throw Error('unexpected signaling');
  },r=>{report=r;},false,refresh);
  try{
    const policy={iceServers:server?[server]:[],iceTransportPolicy:server?'relay':'all'};
    const ok=await client.confirm(server?1:0,policy,()=>true);
    await trial;
    return {receipt:window.donePacket,row:{ok,closed,requests,done,ms:report.ms,
      reason:report.reason,reads:snapshots}};
  }finally{
    client.close();
    RTCPeerConnection.prototype.getStats=native;
    RTCPeerConnection.prototype.close=stop;
  }
}

(async()=>{
  const {source}=await next();
  const browser=await chromium.launch({channel:'msedge',headless:true,
    args:['--disable-background-networking','--no-first-run','--mute-audio']});
  try{
    emit({version:browser.version()});
    for(;;){
      const item=await next();
      if(item.end)break;
      if(item.server&&!/^turn:127\.0\.0\.1:\d{4,5}\?transport=udp$/.test(item.server.urls))
        throw Error('loopback only');
      const page=await browser.newPage({permissions:[],serviceWorkers:'block'});
      let blocked=0;
      try{
        const origin='https://verification.invalid/';
        await page.route('**/*',r=>{
          if(r.request().url()===origin)return r.fulfill({status:200,contentType:'text/html',body:'<!doctype html><body>'});
          blocked++;return r.abort();
        });
        await page.goto(origin);
        await page.addScriptTag({content:source});
        await page.exposeFunction('handshake',async packet=>{
          emit({packet});
          const reply=await next();
          const host=reply.sdp.split(/\r?\n/).filter(s=>s.startsWith('a=candidate:'));
          if(host.length!==1||!/^a=candidate:\S+ 1 udp \d+ 127\.0\.0\.1 \d+ typ host(?: |$)/i.test(host[0]))
            throw Error('loopback answer only');
          return reply;
        });
        const {receipt,row}=await page.evaluate(run,item);
        emit({receipt,row:{...row,blocked}});
      }finally{await page.close();}
    }
  }finally{await browser.close();}
})().then(()=>process.exit(0),()=>process.exit(1));
