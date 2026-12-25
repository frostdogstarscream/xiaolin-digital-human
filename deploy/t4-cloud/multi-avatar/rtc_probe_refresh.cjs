'use strict';
// Diagnostic adjunct for rtc_relay_upgrade.cjs. Only the isolated origin can
// enable it. No additional getStats calls, TURN allocations or media peers.
const {exerciseRelay,install}=require('./rtc_relay_upgrade.cjs');

function attach(refresh){
  if(location.origin!=='https://127.0.0.1:6445'||window.top!==window)return;
  const descriptor=Object.getOwnPropertyDescriptor(window,'AvatarPathProof');
  if(!descriptor?.set||typeof refresh!=='boolean')throw Error('Expected path probe');
  let enabled;
  Object.defineProperty(window,'AvatarPathProof',{
    configurable:true,
    set(api){
      const begin=api.watch;
      api.watch=function(options){
        if(options.receipt||options.refresh!==undefined)throw Error('Conflicting path flags');
        // Record consumption of the flag, not just the requested test arm.
        return begin({...options,get refresh(){enabled=refresh;return refresh;}});
      };
      descriptor.set.call(window,api);
    },
  });
  window.RTCPeerConnection=class extends window.RTCPeerConnection{
    setLocalDescription(...args){
      // The underlying observer registers its entry before the first await.
      const result=super.setLocalDescription(...args);
      const e=window.trialEvents.at(-1);
      if(!e?.data||this.getTransceivers().length!==0)return result;
      e.refresh=enabled;
      e.reads=[];
      let target,first;
      const apply=this.setRemoteDescription.bind(this);
      this.setRemoteDescription=desc=>{
        target=window.AvatarPathProof.endpoint(desc.sdp);
        return apply(desc);
      };
      const stats=this.getStats.bind(this);
      this.getStats=async(...args)=>{
        const report=await stats(...args);
        const tx=[...report.values()].filter(t=>t.type==='transport'&&t.selectedCandidatePairId);
        const t=tx[0],p=report.get(t?.selectedCandidatePairId);
        const l=report.get(p?.localCandidateId),r=report.get(p?.remoteCandidateId);
        const identity=[t?.id,t?.selectedCandidatePairId,p?.localCandidateId,p?.remoteCandidateId];
        first??=identity;
        const kind=e.tier===1?['host','prflx','srflx'].includes(l?.candidateType)&&!l?.relayProtocol:
          e.tier===2&&l?.candidateType==='relay'&&l.relayProtocol==='udp';
        // Export only bounded enums and booleans. No IDs, endpoints or tickets.
        const count=n=>Number.isFinite(n)&&n>=0?(n>0?1:0):-1;
        if(e.reads.length>=4)e.overflow=true;
        else e.reads.push({
          at:Math.round(performance.now()),
          transport:tx.length===1,dtls:t?.dtlsState==='connected',
          state:['succeeded','failed','waiting','frozen','in-progress'].includes(p?.state)?p.state:'other',
          nominated:p?.nominated===true,tx:count(p?.bytesSent),rx:count(p?.bytesReceived),
          udp:l?.protocol==='udp'&&r?.protocol==='udp',kind,
          peer:!!target&&r?.candidateType==='host'&&r.address===target.address&&r.port===target.port,
          same:identity.every((v,i)=>typeof v==='string'&&v===first[i]),
          connected:this.connectionState==='connected',
        });
        return report;
      };
      return result;
    }
  };
}

async function exerciseRefresh(page,scenario){
  if(!/^[AB]-(?:direct|recover|rollback|held)$/.test(scenario)||typeof scenario!=='string')
    throw Error('Unknown refresh trial');
  const relay={
    // Playwright does not guarantee ordering across separate init scripts.
    // Install both observers in one script using only the fixed cases above.
    addInitScript(fn,name){
      if(fn!==install||name!=='proof-'+scenario.slice(2))throw Error('Unexpected script');
      return page.addInitScript({content:
        '('+install.toString()+')('+JSON.stringify(name)+');\n('+attach.toString()+')('+(scenario[0]==='B')+');'});
    },
    goto:page.goto.bind(page),
    waitForFunction:page.waitForFunction.bind(page),
    evaluate:page.evaluate.bind(page),
  };
  await exerciseRelay(relay,'proof-'+scenario.slice(2));
  page.goto=relay.goto;
}
module.exports={exerciseRefresh,attach};
