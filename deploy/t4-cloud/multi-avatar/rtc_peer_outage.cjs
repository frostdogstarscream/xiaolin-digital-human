'use strict';
// Isolated Edge fixture. No candidate, selected-pair, getStats or media overrides.
// Only the demo's connection-state notifications are delayed on the target peer.
const SCENARIOS=['blink','linger','second'];

async function exerciseOutage(page,scenario){
  if(!SCENARIOS.includes(scenario))throw Error('Unknown outage scenario');
  await page.addInitScript(install,scenario);
  const navigate=page.goto.bind(page);
  page.goto=async(url,...args)=>{
    if(url!=='https://127.0.0.1:6445/')throw Error('Unexpected test page');
    const response=await navigate(url,...args);
    await page.waitForFunction(()=>{
      if(window.outageRefused)throw Error('Unsafe outage fixture');
      const q=window.qwenDemo,old=window.trialEvents.find(e=>e.outageMs!=null);
      const current=window.trialEvents.at(-1);
      return !!(old && performance.now()-old.outageMs>=18000 && old.checkedMs &&
        current?.frameMs && current.selected && !current.closedMs && q?.ready && q.listening &&
        q.wakeState==='waiting' && q.pc?.connectionState==='connected');
    },null,{timeout:62000});
    await page.evaluate(()=>{
      const current=window.trialEvents.at(-1);
      if(!current.frameMs || current.closedMs)throw Error('No final media');
      current.questionsMs=Math.round(performance.now());
    });
    return response;
  };
}

function install(scenario){
  if(location.origin!=='https://127.0.0.1:6445'||window.top!==window)return;
  if(!['blink','linger','second'].includes(scenario))return;
  const Native=window.RTCPeerConnection;
  const now=()=>Math.round(performance.now());
  const events=window.trialEvents=[];
  const target=scenario==='second'?2:1;
  const reject=()=>{window.outageRefused=true;};
  const standby=q=>!!(q?.ready && q.listening && q.wakeState==='waiting' &&
    !q.provider && !document.hidden && !q.userSpeaking && !q.speaking &&
    !q.coordinating && !q.thinking && q.ws?.readyState===1);

  window.RTCPeerConnection=class extends Native{
    async setLocalDescription(description){
      if(!this.getTransceivers().some(t=>t.receiver.track.kind==='video'))
        return super.setLocalDescription(description);
      const policy=this.getConfiguration();
      const urls=(policy.iceServers||[]).flatMap(s=>[].concat(s.urls));
      const tier=policy.iceTransportPolicy!=='relay'?1:urls.some(u=>u.endsWith('?transport=udp'))?2:3;
      const e={tier,ms:now(),probe:false};
      events.push(e);
      const ordinal=events.length;
      const close=this.close.bind(this);
      let masking=false;
      const uncover=()=>{
        if(masking){delete this.connectionState;masking=false;}
      };
      this.close=()=>{
        uncover();
        e.closedMs??=now();
        return close();
      };
      if(ordinal===1 && scenario==='second'){
        e.injected=true;
        throw new DOMException('Controlled initial offer failure','OperationError');
      }
      this.addEventListener('connectionstatechange',async()=>{
        if(this.connectionState!=='connected'||e.readyMs!=null)return;
        e.readyMs=now();
        const video=document.querySelector('#avatar');
        video?.requestVideoFrameCallback(()=>{
          if(window.qwenDemo?.pc===this)e.frameMs??=now();
        });
        try{
          // Connection notification and the native stats collector have
          // independent clocks. No intervention until a single report proves
          // this exact connected peer and the requested route.
          const delay=ms=>new Promise(r=>setTimeout(r,ms));
          const limit=e.readyMs+1600;
          e.routeReads=[];
          let identity;
          for(let pass=0;pass<8;pass++){
            if(this.connectionState!=='connected'||e.closedMs!=null||now()>=limit)return reject();
            let timer;
            const timed=new Promise(r=>{timer=setTimeout(()=>r(null),limit-now());});
            let stats;
            try{stats=await Promise.race([this.getStats(),timed]);}
            finally{clearTimeout(timer);}
            if(!stats||now()>=limit||this.connectionState!=='connected'||e.closedMs!=null)return reject();
            const tx=[...stats.values()].filter(r=>r.type==='transport'&&r.selectedCandidatePairId);
            const tr=tx[0],pair=stats.get(tr?.selectedCandidatePairId);
            const local=stats.get(pair?.localCandidateId);
            const picked=local?.candidateType==='relay'?local.relayProtocol:local?.candidateType;
            const want=['','prflx','udp','tcp'][tier];
            const state=['succeeded','in-progress','waiting','frozen','failed'].includes(pair?.state)?
                pair.state:'missing';
            const dtls=['connected','connecting','new','failed','closed'].includes(tr?.dtlsState)?
                tr.dtlsState:'missing';
            const key=[tr?.id,tr?.selectedCandidatePairId,pair?.localCandidateId,pair?.remoteCandidateId];
            const bound=key.every(k=>typeof k==='string'&&k.length>0);
            if(bound)identity??=key;
            const same=!!identity&&bound&&identity.every((v,i)=>v===key[i]);
            const candidate=local==null?'pending':local.protocol==='udp'&&picked===want?'match':'wrong';
            const ready=tx.length===1&&dtls==='connected'&&candidate==='match'&&same&&
              state==='succeeded'&&pair.nominated===true;
            e.routeReads.push({at:now(),count:Math.min(tx.length,2),state,dtls,same,bound,candidate,
              nominated:pair?.nominated===true});
            if(tx.length>1||state==='failed'||['failed','closed'].includes(dtls)||candidate==='wrong'||
               identity&&!same)return reject();
            if(ready){e.selected=picked;break;}
            if(pass===7||now()+120>=limit)return reject();
            await delay(120);
          }
          if(!e.selected)return reject();
          if(ordinal!==target)return;
          const q=window.qwenDemo;
          while(q?.pc===this && now()-e.readyMs<10000 && !(standby(q)&&e.frameMs))await delay(50);
          if(!standby(q)||q.pc!==this||e.frameMs==null||this.connectionState!=='connected'||
             Object.hasOwn(this,'connectionState'))return reject();
          const state=value=>{
            if(q.pc!==this||e.closedMs!=null)throw Error('Replaced peer');
            Object.defineProperty(this,'connectionState',{configurable:true,value});
            masking=true;
            this.onconnectionstatechange();
          };
          e.armed=!!q.peerDeadline;
          e.outageMs=now();
          state('disconnected');
          await delay(1800);
          e.connectingMs=now();
          state('connecting');
          await delay(scenario==='blink'?2200:8200);
          e.checkedMs=now();
          if(e.closedMs==null){
            uncover();
            if(q.pc!==this||this.connectionState!=='connected')return reject();
            e.restoredMs=now();
            this.onconnectionstatechange();
          }
        }catch{uncover();reject();}
      });
      return super.setLocalDescription(description);
    }
  };
}
module.exports={exerciseOutage,install};
