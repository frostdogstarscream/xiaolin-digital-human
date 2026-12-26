'use strict';
// Shadow observation only. Never alter the peer, getStats or playout.
// No model socket, no actual hangup. Never persist candidate or source IDs.
const {detail,causes}=require('./rtc_snapshot_diagnostics.cjs');

function check({notice:n,duration,speech,fixture,gap}){
  if(!n||typeof n!=='object'||Object.keys(n).length!==2||!['A','B'].includes(n.arm)||
     ![300,2400].includes(n.delay)||duration!==14||speech!==undefined||fixture||gap)
    throw Error('isolated notice trial only');
}

function evidence(rows,pc,detail,causes){
  const transports=[...rows.values()].filter(r=>r.type==='transport');
  const t=transports.length===1?transports[0]:null;
  const pair=t&&rows.get(t.selectedCandidatePairId);
  const l=pair&&rows.get(pair.localCandidateId),r=pair&&rows.get(pair.remoteCandidateId);
  const d=detail(transports.length,t,pair,l,r,pc.connectionState,pc.iceConnectionState);
  const relay=l?.candidateType==='relay'&&['tcp','udp'].includes(l.relayProtocol)?l.relayProtocol:
    ['host','prflx'].includes(l?.candidateType)&&!l.relayProtocol?'direct':'unknown';
  return {detail:d,issues:causes(d),relay};
}

function record(rows){return evidence(rows,window.pc,detail,causes);}

function start({arm,delay}){
  const {pc,obs}=window,video=document.querySelector('video'),stream=video.srcObject;
  const now=()=>performance.now();
  const after=(t,fn)=>setTimeout(fn,Math.max(0,t-now()));
  const trace=[],events=[],reads=[],transitions=[];
  const state=()=>({peer:pc.connectionState,ice:pc.iceConnectionState});
  const result={arm,delay,trace,events,reads,transitions,initial:state()};
  let mask=null,deadline,origin=null;
  const at=()=>Math.round(now()-origin);
  const change=()=>{if(transitions.length<24)transitions.push({at:at(),...state()});};
  const shadow={
    get connectionState(){return mask||pc.connectionState;},
    get iceConnectionState(){return pc.iceConnectionState;},
    getReceivers:()=>pc.getReceivers(),
    async getStats(){
      const read={at:at()};
      reads.push(read);
      const stats=await pc.getStats();
      Object.assign(read,window.noticeRecord(stats),{end:at()});
      return stats;
    }
  };
  function expire(){
    events.push({at:at(),...state(),frames:obs.frames.length,
      lastFrame:obs.frames.length?Math.round(now()-obs.frames.at(-1)[5]):null});
  }
  const owner={readyState:1}, context=()=>({idle:true,session:'lab',owner,video,stream});
  const begin=after(obs.first+delay,()=>{
    origin=now();
    result.begin=Math.round(origin-obs.first);
    result.before=state();
    pc.addEventListener('connectionstatechange',change);
    pc.addEventListener('iceconnectionstatechange',change);
    deadline=arm==='B'?
      AvatarMediaGrace.watch(AvatarTransport,shadow,()=>true,expire,()=>{},context,window,trace):
      AvatarTransport.peerDeadline(shadow,()=>true,expire,()=>{});
    deadline.observe();
    mask='disconnected';deadline.observe();
    after(origin+1700,()=>{result.changed=at();mask='connecting';deadline.observe();});
    after(origin+10000,()=>{
      result.duration=at();
      mask=null;deadline.observe();
      result.restored=pc.connectionState==='connected';
      result.finalReads=reads.length;
      deadline.close();
    });
  });
  window.finishNotice=()=>{
    clearTimeout(begin);
    pc.removeEventListener('connectionstatechange',change);
    pc.removeEventListener('iceconnectionstatechange',change);
    deadline?.close();
    result.end=pc.connectionState==='connected';
    return result;
  };
}

async function install(page){
  const fs=require('node:fs'),path=require('node:path');
  const local=fs.existsSync(path.join(__dirname,'rtc_media_grace.js'))?
    __dirname:path.resolve(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2');
  for(const f of ['rtc_transport.js','rtc_media_grace.js'])
    await page.addScriptTag({content:fs.readFileSync(path.join(local,f),'utf8')});
  await page.addScriptTag({content:'(()=>{'+[detail,causes,evidence,record,start].map(f=>f.toString()).join('\n')+
      '\nwindow.noticeRecord=record;window.beginNotice=start;})();'});
}
module.exports={check,evidence,install};
