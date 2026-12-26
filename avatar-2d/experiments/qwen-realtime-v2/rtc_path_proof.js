// An optional bidirectional check, separate from the active audio/video peer.
(function(root){
'use strict';
const label='avatar-path-v1';

function parameters(sdp){
  const lines=sdp.split(/\r?\n/);
  const one=prefix=>{
    const selected=lines.filter(s=>s.startsWith(prefix));
    if(selected.length!==1)throw Error('Ambiguous preflight description');
    return selected[0].slice(prefix.length);
  };
  if(!one('m=').startsWith('application ')||one('a=mid:')!=='0')throw Error('Expected data only');
  return {ufrag:one('a=ice-ufrag:'),password:one('a=ice-pwd:'),fingerprint:one('a=fingerprint:sha-256 ')};
}

function endpoint(sdp){
  const lines=sdp.split(/\r?\n/);
  const media=lines.filter(l=>l.startsWith('m='));
  const ice=lines.filter(l=>l.startsWith('a=candidate:'));
  if(media.length!==1||!media[0].startsWith('m=application ')||ice.length!==1)throw Error('Expected one data path');
  const [,component,protocol,,address,raw,typ,kind]=ice[0].split(' ');
  const port=Number(raw);
  if(component!=='1'||protocol?.toLowerCase()!=='udp'||typ!=='typ'||kind!=='host'||
     !Number.isInteger(port)||port<1024||port>65535||!/^(\d{1,3}\.){3}\d{1,3}$/.test(address)||
     address.split('.').some(x=>Number(x)>255))throw Error('Unexpected endpoint');
  return {address,port};
}

// A read never borrows bytes, nomination or a candidate from another read.
// Only the same connected transport and the same two endpoints can settle.
const byteCount = n => Number.isSafeInteger(n) && n>=0;
const key = s => typeof s==='string' && s.length>0;
// Some adapters expose only the map key. If the record also names itself,
// its identity must agree with the selected transport and the map.
function belongs(row,id,type,transport){
  return !!row && (row.id===undefined||row.id===id) &&
    (row.type===undefined||row.type===type) &&
    (row.transportId===undefined||row.transportId===transport);
}
function candidate(stats,tier,peer){
  const transports=[...stats.entries()].filter(([,t])=>t?.type==='transport'&&t.selectedCandidatePairId);
  if(transports.length!==1)return;
  const [transport,t]=transports[0];
  if(!belongs(t,transport,'transport',transport)||t.dtlsState!=='connected')return;
  // A pair may have been selected again between polls. An absent
  // optional count can only match another absent count.
  const changes=t.selectedCandidatePairChanges;
  if(changes!==undefined&&!byteCount(changes))return;
  const id=t.selectedCandidatePairId,pair=stats.get(id);
  if(!belongs(pair,id,'candidate-pair',transport)||pair.nominated!==true)return;
  const {localCandidateId:l,remoteCandidateId:r,bytesSent,bytesReceived,timestamp}=pair;
  const ids=[transport,id,l,r];
  if(!ids.every(key)||new Set(ids).size!==ids.length||
      !byteCount(bytesSent)||!byteCount(bytesReceived)||
      timestamp!==undefined&&(!Number.isFinite(timestamp)||timestamp<0))return;
  const local=stats.get(l),remote=stats.get(r);
  if(!belongs(local,l,'local-candidate',transport)||!belongs(remote,r,'remote-candidate',transport)||
      local.protocol!=='udp'||remote.protocol!=='udp'||remote.address!==peer.address||
      remote.port!==peer.port||remote.candidateType!=='host')return;
  const matches=tier===1?local.candidateType==='relay'&&local.relayProtocol==='udp':
      tier===0&&!local.relayProtocol&&['host','srflx','prflx'].includes(local.candidateType);
  // Never retain a mutable RTCStats entry. Only this probe sees its evidence.
  if(matches)return {ids,changes,kind:local.candidateType,state:pair.state,bytesSent,bytesReceived,timestamp};
}

function consistent(old,path){
  return path.ids.every((v,i)=>v===old.ids[i])&&path.kind===old.kind&&path.changes===old.changes&&
    path.bytesSent>=old.bytesSent&&path.bytesReceived>=old.bytesReceived&&
    (old.timestamp===undefined||path.timestamp>old.timestamp);
}

function complete(path){
  return path.state==='succeeded'&&path.bytesSent>0&&path.bytesReceived>0;
}

function selected(stats,tier,peer){
  const path=candidate(stats,tier,peer);
  return !!path&&complete(path);
}

function policyFor(policy,tier){
  if(!policy||![0,1].includes(tier)||policy.iceTransportPolicy!==(tier?'relay':'all'))
    throw Error('Unknown preflight path');
  const iceServers=policy.iceServers.flatMap(server=>{
    const urls=[].concat(server.urls).filter(u=>typeof u==='string'&&
        (tier?/^turn:[^?]+\?transport=udp$/i.test(u):/^stun:/i.test(u)));
    return urls.length?[{...server,urls}]:[];
  });
  if(tier&&!iceServers.length)throw Error('No explicit UDP relay');
  return {iceServers,iceTransportPolicy:policy.iceTransportPolicy,iceCandidatePoolSize:0,bundlePolicy:'max-bundle'};
}

function client(send,observe=()=>{},receipt=false,refresh=false){
  // Independent experiment. Never change the verified early-release path.
  const settle=refresh===true&&receipt===false;
  let active=null,disposed=false;
  function answer(event){
    if(!active||event?.type!=='route_answer'||active.ticket!==event.ticket)return;
    active.receive(event.sdp);
  }
  function close(){
    disposed=true;
    active?.finish(false,'cancelled');
  }
  function confirm(tier,route,eligible){
    const ready=()=>{try{return eligible()===true;}catch{return false;}};
    if(disposed||active||!ready())return Promise.resolve(false);
    const started=performance.now(),deadline=started+2500;
    return new Promise(resolve=>{
      let pc,ch,timer,watch,ticket,addressed=false,received=false,ended=false,peer;
      let echoed=false,recheck,previous;
      const fresh=()=>!ended&&!disposed&&performance.now()<deadline&&ready();
      function finish(ok,reason){
        if(ended)return;
        ended=true;active=null;
        clearTimeout(timer);clearInterval(watch);clearTimeout(recheck);
        if(addressed)try{
          const verified=receipt===true && ok && !disposed && performance.now()<deadline && ready();
          send({type:'route_done',ticket,...(verified?{verified:true}:{})});
        }catch{}
        if(ch)ch.onmessage=ch.onopen=ch.onerror=ch.onclose=null;
        if(pc){
          pc.onconnectionstatechange=null;
          try{pc.close();}catch{}
        }
        const valid=ok&&!disposed&&performance.now()<deadline&&ready();
        resolve(valid);
        try{observe({tier,ok:valid,reason:valid?'confirmed':ok?'ineligible':reason,
                     ms:Math.round(performance.now()-started)});}catch{}
      }
      const fail=()=>finish(false,'unavailable');
      async function receive(sdp){
        if(!addressed||received||!fresh())return;
        received=true;
        try{
          peer=endpoint(sdp);
          await pc.setRemoteDescription({type:'answer',sdp});
        }catch{fail();}
      }
      async function start(){
        pc=new RTCPeerConnection(policyFor(route,tier));
        ch=pc.createDataChannel(label);
        ch.onerror=ch.onclose=fail;
        pc.onconnectionstatechange=()=>{
          if(!ended&&['closed','disconnected','failed'].includes(pc.connectionState))fail();
        };
        ch.onopen=()=>{
          if(!fresh()||!received)return fail();
          try{ch.send('check:'+ticket);}catch{fail();}
        };
        async function verify(attempt){
          if(!fresh())return finish(false,'ineligible');
          try{
            const stats=await pc.getStats();
            if(ended)return;
            if(!fresh()||pc.connectionState!=='connected'||ch.readyState!=='open')
              return finish(false,'unverified');
            if(!settle)return finish(selected(stats,tier,peer),'unverified');
            const path=candidate(stats,tier,peer);
            if(!path||previous&&!consistent(previous,path))return finish(false,'unverified');
            if(complete(path))return finish(true,'confirmed');
            const delay=[60,80,120][attempt];
            if(!delay||performance.now()+delay>=deadline||
                !['succeeded','in-progress'].includes(path.state))
              return finish(false,'unverified');
            previous=path;
            recheck=setTimeout(()=>verify(attempt+1),delay);
          }catch{fail();}
        }
        ch.onmessage=({data})=>{
          if(echoed||!fresh()||data!=='ok:'+ticket)return fail();
          echoed=true;
          return verify(0);
        };
        const offer=await pc.createOffer();
        if(!fresh())return fail();
        await pc.setLocalDescription(offer);
        if(!fresh())return fail();
        // Never forward the offer, network addresses or media candidates.
        const info=parameters(offer.sdp);
        addressed=true;
        send({type:'route_check',ticket,tier,...info});
      }
      try{
        ticket=Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('');
        active={finish,receive,ticket};
        timer=setTimeout(()=>finish(false,'timeout'),2500);
        watch=setInterval(()=>{if(!fresh())finish(false,'ineligible');},75);
        start().catch(fail);
      }catch{fail();}
    });
  }
  return {confirm,answer,close,cancel:()=>active?.finish(false,'ineligible')};
}

// A failed direct end-to-end probe must not mask a working UDP relay.
// A failed or interrupted check never inherits a vote from a different path.
function check(controller,pc,now,eligible,transport,config,upgrade,proof){
  let stopped=false;
  const ready=()=>{
    if(!stopped&&!eligible())stopped=true;
    return !stopped;
  };
  const verify=async(tier,test)=>{
    if(!ready()||(test&&!(await test(config)))||!ready())return false;
    const policy=transport.routeController().choose(config,0,false,tier?'udp':'direct');
    return proof.confirm(tier,policy,ready);
  };
  // The data-only relay already needs an allocation. Never make a
  // second allocation just to check that the first one could be made.
  return controller.check(pc,now,ready,()=>verify(0,transport.probeUdp),upgrade,()=>verify(1));
}

// A polling interval cannot detect a complete wake/standby cycle between two
// samples. A signal ends both the in-flight round and any previous vote.
function watch({controller,pc,eligible,transport,config,upgrade,send,observe,receipt=false,refresh=false}){
  const proof=client(send,observe,receipt,refresh);
  let generation=0,disposed=false;
  function interrupt(){
    if(disposed)return;
    generation++;
    // Keep the current tier and the existing switch cooldown. Demand two
    // fresh rounds after the application has returned to quiet standby.
    controller.attach(pc,performance.now());
    proof.cancel();
  }
  function signal(event){
    if((event.type==='wake_state'&&(event.state!=='waiting'||event.listening!==true))||
       ['wake_detected','speech_started','speech_stopped','user_text','response_started',
        'interrupted','listen_ready','provider_ready','provider_stopped','avatar_changed',
        'settings_changed','coordinating','playing'].includes(event.type))interrupt();
  }
  function run(){
    if(disposed)return;
    const own=generation;
    const ready=()=>!disposed&&generation===own&&eligible();
    return check(controller,pc,performance.now(),ready,transport,config,
      tier=>{if(ready())upgrade(tier);},proof);
  }
  function close(){
    if(disposed)return;
    disposed=true;
    document.removeEventListener('visibilitychange',interrupt);
    proof.close();
  }
  document.addEventListener('visibilitychange',interrupt);
  return {check:run,interrupt,signal,answer:proof.answer,close};
}

const api={client,check,watch,selected,policyFor,parameters,endpoint};
if(typeof module==='object'&&module.exports)module.exports=api;
else root.AvatarPathProof=api;
})(globalThis);
