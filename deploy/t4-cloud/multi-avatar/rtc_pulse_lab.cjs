'use strict';
// A and B share the exact WebSocket, ICE controller, paths and temporary data
// peers. Inject a brief lifecycle event in the same JS task as an answer.
const {main}=require('./rtc_path_lab.cjs');
const cases=['quiet','wake','speech','visibility','between','quiet_udp'];

function validate(m){
  if(m.action==='start'&&!cases.includes(m.event))throw Error('event');
}

async function start(m){
  const ws=window.localSignal=new WebSocket(m.url);
  await new Promise((resolve,reject)=>{
    const timer=setTimeout(reject,3500);
    ws.onopen=()=>{clearTimeout(timer);resolve();};
    ws.onerror=()=>{clearTimeout(timer);reject();};
  });
  window.testArm=m.arm;
  window.demoEvent=m.event;
  window.seed=true;
  window.round=0;
  window.pulse=phase=>{
    const trace=window.trace,kind=window.demoEvent,voice=window.voice;
    if(trace.pulse!=='none')throw Error('duplicate');
    trace.pulse=kind;
    trace.phase=phase;
    const start=performance.now();
    const signal=e=>window.checked.signal?.(e);
    if(kind==='visibility'){
      // Dispatch the events, without toggling the actual display of this machine.
      document.dispatchEvent(new Event('visibilitychange'));
      document.dispatchEvent(new Event('visibilitychange'));
    }else if(kind==='wake'){
      voice.wakeState='checking';
      signal({type:'wake_detected'});
      voice.wakeState='waiting';
      signal({type:'wake_state',state:'waiting',listening:true});
    }else if(kind==='speech'){
      voice.userSpeaking=true;
      signal({type:'speech_started'});
      voice.userSpeaking=false;
      signal({type:'wake_state',state:'waiting',listening:true});
    }else if(kind==='between'){
      signal({type:'settings_changed'});
    }else throw Error('unexpected');
    trace.pulseMicros=Math.round((performance.now()-start)*1000);
  };
  ws.onmessage=({data})=>{
    const e=JSON.parse(data);
    if(e.type!=='route_answer')throw Error('invalid event');
    if(window.round===2&&['wake','speech','visibility'].includes(window.demoEvent))window.pulse('answer');
    window.checked.answer(e);
  };
}

async function probe(m){
  const {pc,controller,AvatarTransport:api,AvatarPathProof:proof}=window;
  const started=performance.now(),initial=window.mark.frames;
  window.time+=m.advance;
  window.round++;
  window.voice={wakeState:'waiting',listening:true};
  const trace=window.trace={at:window.time,direct:null,udp:null,vote:null,checks:[],
    pulse:'none',phase:'none',pulseMicros:0};
  const ice=m.stun===null?[]:[{urls:'stun:127.0.0.1:'+m.stun}];
  const config=window.currentIce??={};
  config.iceServers=ice.concat(m.proofUdp);
  const eligible=()=>window.pc===pc&&pc.connectionState==='connected'&&
    !document.hidden&&api.idle(window.voice)&&window.voice.listening&&window.voice.wakeState==='waiting';
  const upgrade=tier=>{window.trace.vote=window.promoted=tier;};
  const transport={...api,probeUdp:async cfg=>window.trace.direct=await api.probeUdp(cfg)};
  if(!window.checked){
    const send=item=>window.localSignal.send(JSON.stringify(item));
    const observe=item=>window.trace.checks.push(item);
    // Only the existing 30 s route clock is accelerated. Browser timers,
    // media progress, receipt deadlines and server I/O run in real time.
    const timed={
      attach:p=>controller.attach(p,window.time),
      check:(p,now,...args)=>controller.check(p,window.time,...args)
    };
    window.checked=window.testArm==='A'?proof.client(send,observe):
      proof.watch({controller:timed,pc,eligible,transport,config,upgrade,send,observe});
  }
  if(window.testArm==='A'){
    await proof.check(controller,pc,window.time,eligible,transport,config,upgrade,window.checked);
  }else await window.checked.check();
  if(window.round===1&&window.demoEvent==='between')window.pulse('between');
  return {...trace,speech:false,spent:Math.round(performance.now()-started),
      live:eligible(),frames:window.mark.frames-initial};
}

if(require.main===module)main({start,probe,validate}).catch(()=>{
  process.stdout.write(JSON.stringify({error:'pulse_lab'})+'\n');
  process.exitCode=1;
});
module.exports={validate};
