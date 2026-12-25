'use strict';
// Browser-only fault injection for the isolated validation page. Do not
// substitute a selected candidate or touch any other peer on the computer.
async function exerciseRelay(page, scenario) {
  if (!['stay','recover','rollback','direct','deadline','stats',
        'proof-direct','proof-recover','proof-rollback','proof-held'].includes(scenario)) throw Error('Unknown fallback case');
  await page.addInitScript(install, scenario);
  const navigate = page.goto.bind(page);
  page.goto = async (url, ...args) => {
    if (url !== 'https://127.0.0.1:6445/') throw Error('Unapproved validation origin');
    const result = await navigate(url,...args);
    // Both arms wait the same interval starting at the first *rendered* TCP
    // frame. This also covers a failed promotion and the bounded retry.
    await page.waitForFunction(() => {
      const t = window.trialEvents.find(e => e.selected === 'tcp' && e.frameMs);
      const q = window.qwenDemo;
      return t && performance.now()-t.frameMs >= 85000 && q?.ready && q.listening &&
        q.wakeState === 'waiting' && q.pc?.connectionState === 'connected';
    }, null, {timeout: 136000});
    await page.evaluate(() => {
      const last = window.trialEvents.filter(e => !e.probe).at(-1);
      if (!last?.frameMs || last.closedMs) throw Error('No final rendered peer');
      last.questionsMs = Math.round(performance.now());
    });
    return result;
  };
}

function install(scenario) {
  if (location.origin !== 'https://127.0.0.1:6445' || window.top !== window) return;
  const Peer = window.RTCPeerConnection;
  const events = window.trialEvents = [];
  const now = () => Math.round(performance.now());
  const waiting = () => {
    const q = window.qwenDemo;
    return !!(q?.ready && q.listening && q.wakeState === 'waiting' &&
      !q.provider && !document.hidden);
  };
  // The optional path trial observes only the disposable data peer. Keep
  // tickets, session descriptions, server names and candidate addresses out.
  const pathTrial = scenario.startsWith('proof-');
  if (pathTrial) {
    scenario = scenario.slice(6);
    Object.defineProperty(window, 'AvatarPathProof', {
      configurable:true,
      set(api) {
        Object.defineProperty(window, 'AvatarPathProof', {
          configurable:true, writable:true, value:api
        });
        const watch=api.watch;
        api.watch=function(options){
          return watch({...options, observe:result=>{
            const last=events.filter(e=>e.data===true).at(-1);
            if (!last || last.proofMs != null || last.tier!==result.tier+1) return;
            last.proofMs=now();
            last.accepted=result.ok===true;
            last.reason=['confirmed','timeout','cancelled','unavailable','unverified','ineligible']
              .includes(result.reason)?result.reason:'unknown';
          }});
        };
      }
    });
  }
  if(scenario==='stats'){
    // Intercept the validation page's own performance timer once. The
    // selection audit, render sampler and test-runner stats remain real.
    Object.defineProperty(window,'AvatarPerformance',{
      configurable:true,
      set(api){
        Object.defineProperty(window,'AvatarPerformance',{value:api,configurable:true,writable:true});
        const watch=api.watch;
        api.watch=function(...args){
          const every=window.setInterval;
          window.setInterval=function(f,delay,...rest){
            if(delay!==1000)return every.call(window,f,delay,...rest);
            return every.call(window,function(...values){
              const pc=window.qwenDemo?.pc;
              const e=events.filter(x=>!x.probe).at(-1);
              if(!pc || !e?.frameMs || e.selected!=='tcp' || now()-e.frameMs<6000 ||
                 !waiting() || pc.connectionState!=='connected')return f.apply(this,values);
              const own=Object.getOwnPropertyDescriptor(pc,'getStats');
              const real=pc.getStats;
              try{
                pc.getStats=function(...params){
                  if(!e.statsHeldMs){
                    e.statsHeldMs=now();
                    e.heldIdle=waiting();
                    const video=document.querySelector('#avatar');
                    function rendered(){
                      if(window.qwenDemo?.pc!==pc)return;
                      if(now()-e.statsHeldMs>=10000){
                        e.afterHeldMs=now();
                        return;
                      }
                      video.requestVideoFrameCallback(rendered);
                    }
                    video.requestVideoFrameCallback(rendered);
                    return new Promise(()=>{});
                  }
                  e.statsNextMs??=now();
                  e.statsLater=(e.statsLater||0)+1;
                  return real.apply(pc,params);
                };
                return f.apply(this,values);
              }finally{
                if(own)Object.defineProperty(pc,'getStats',own);
                else delete pc.getStats;
              }
            },delay,...rest);
          };
          try{return watch.apply(this,args);}
          finally{window.setInterval=every;}
        };
      },
    });
  }
  let mediaAttempts = 0;
  const observations = new WeakMap();
  window.RTCPeerConnection = class extends Peer {
    constructor(...args) {
      super(...args);
      // Register before the caller can close the probe in its own ICE handler.
      this.addEventListener('icecandidate', ({candidate:c}) => {
        const e = observations.get(this);
        if (!e) return;
        if (c?.protocol === 'udp' && c.type === 'srflx') e.reflexiveMs ??= now();
        if (c?.protocol === 'udp' && c.type === 'relay' &&
            (c.relayProtocol == null || c.relayProtocol === 'udp')) e.allocatedMs ??= now();
      }, {capture:true});
    }
    async setLocalDescription(description) {
      const policy = this.getConfiguration();
      const urls = policy.iceServers.flatMap(x => [].concat(x.urls));
      const tier = policy.iceTransportPolicy !== 'relay' ? 1 :
        urls.some(u => u.endsWith('?transport=udp')) ? 2 : 3;
      const tracks = this.getTransceivers().length;
      const data = pathTrial && tracks===0;
      const probe = data || tracks===1;
      const e = {tier, probe, ms:now(), waiting:waiting()};
      events.push(e);
      observations.set(this, e);
      if (pathTrial) {
        e.data=data;
        e.proofBound=!!window.qwenDemo?.pathProof;
        if (data) {
          const old=window.qwenDemo?.pc;
          e.liveStart=old?.connectionState==='connected';
          const remote=this.setRemoteDescription.bind(this);
          this.setRemoteDescription = desc=>{
            e.answerMs=now();
            if (scenario==='held' && tier===2) {
              // Model an unresponsive alternate path on this disposable
              // channel only. The old media and its control socket stay up.
              e.held=true;
              return new Promise(()=>{});
            }
            return remote(desc);
          };
          const stats=this.getStats.bind(this);
          this.getStats=async (...args)=>{
            const s=await stats(...args);
            const t=[...s.values()].find(x=>x.type==='transport' && x.selectedCandidatePairId);
            const pair=s.get(t?.selectedCandidatePairId);
            const local=s.get(pair?.localCandidateId);
            const target=s.get(pair?.remoteCandidateId);
            e.checkedMs=now();
            e.twoWay=!!(t?.dtlsState==='connected' && pair?.state==='succeeded' &&
                 pair.nominated===true && pair.bytesSent>0 && pair.bytesReceived>0 &&
                 target?.protocol==='udp' && target.candidateType==='host' && local?.protocol==='udp' &&
                 (tier===1 ? ['host','prflx','srflx'].includes(local.candidateType) && !local.relayProtocol :
                  local.candidateType==='relay' && local.relayProtocol==='udp'));
            return s;
          };
          e.liveEnd=false;
          const dataClose=this.close.bind(this);
          this.close=()=>{
            e.liveEnd=!!(old && window.qwenDemo?.pc===old && old.connectionState==='connected');
            dataClose();
          };
        }
      }
      const close = this.close.bind(this);
      this.close = () => {
        const state = waiting();
        close();
        if (this.connectionState === 'closed' && e.closedMs == null) {
          e.closedMs = now();
          e.idleClose = state;
        }
      };
      if (!probe) {
        mediaAttempts++;
        if (mediaAttempts <= 2 || ((scenario === 'rollback' || scenario === 'held') && mediaAttempts === 4 && tier === 2)) {
          e.injected = true;
          throw new DOMException('Controlled offer failure', 'OperationError');
        }
      } else if (!data && tier === 1 && scenario !== 'direct') {
        // Model an unavailable STUN path on the disposable direct probe
        // only. The UDP relay probe still contacts the real TURN service.
        this.setConfiguration({...policy, iceServers:[]});
        e.noStun = this.getConfiguration().iceServers.length === 0;
        if (scenario === 'deadline') {
          // A disposable direct peer only. Both packages receive the same
          // incomplete signaling step. Media PCs and TURN allocations run normally.
          e.stalled = true;
          return new Promise(() => {});
        }
      }
      if (!probe) this.addEventListener('connectionstatechange',async () => {
        if (this.connectionState !== 'connected' || e.readyMs != null) return;
        e.readyMs = now();
        const video=document.querySelector('#avatar');
        const rendered=()=>{
          if (window.qwenDemo?.pc!==this || this.connectionState!=='connected') return;
          const ts=now();
          e.frameMs??=ts;
          if (pathTrial) {
            e.lastFrameMs=ts;
            video.requestVideoFrameCallback(rendered);
          }
        };
        video?.requestVideoFrameCallback(rendered);
        const stats = await this.getStats();
        const t = [...stats.values()].find(r => r.type === 'transport' && r.selectedCandidatePairId);
        const pair = stats.get(t?.selectedCandidatePairId);
        const local = stats.get(pair?.localCandidateId);
        const remote = stats.get(pair?.remoteCandidateId);
        if (local?.candidateType === 'relay' && ['udp','tcp'].includes(local.relayProtocol)) {
          e.selected = local.relayProtocol;
          e.port = remote?.port;
        } else if (local?.candidateType === 'prflx' && local.protocol === 'udp') {
          e.selected = local.candidateType;
          e.port = remote?.port;
        }
      });
      return super.setLocalDescription(description);
    }
  };
}
module.exports = {exerciseRelay, install};
