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
          const stats=await this.getStats();
          const tr=[...stats.values()].find(r=>r.type==='transport' && r.selectedCandidatePairId);
          const pair=stats.get(tr?.selectedCandidatePairId);
          const local=stats.get(pair?.localCandidateId);
          if(!pair || pair.state!=='succeeded'||!pair.nominated||local?.protocol!=='udp')return reject();
          const picked=local.candidateType==='relay'?local.relayProtocol:local.candidateType;
          if(picked!==['','prflx','udp','tcp'][tier])return reject();
          e.selected=picked;
          if(ordinal!==target)return;
          const delay=ms=>new Promise(r=>setTimeout(r,ms));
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
