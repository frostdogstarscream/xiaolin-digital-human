// Synthetic experiment only. The FIFO never accepts PCM. An ordinal identifies
// a deterministic marker in the offline segmenter. No user input, socket,
// cross-session transfer or persistence is possible through this interface.
(function(root){
'use strict';
function queue(ms,period,owns,emit,clock=globalThis){
  if(![20,40,100].includes(ms)||![80,100].includes(period))throw Error('trial parameters');
  const spacing=ms*period/100;
  const now=()=>clock.performance.now();
  const start=now(),fifo=[];
  let witness=null,lastNow=start,previous=null,count=0,delivered=0,peak=0;
  let due=null,expiry=null,draining=false,ended=false,reason='',last=-Infinity;
  if(!Number.isFinite(start)||start<0)throw Error('trial clock');
  function stop(code='closed'){
    if(ended)return false;
    ended=true;reason=code;fifo.length=0;
    clock.clearTimeout(due);clock.clearTimeout(expiry);due=expiry=null;
    return false;
  }
  function active(t){
    if(ended)return false;
    if(!Number.isFinite(t)||t<lastNow||t-start>=6000)return stop('time');
    lastNow=t;
    try{if(owns()!==true)return stop('owner');}catch{return stop('owner');}
    if(witness===null?t-start>400:t-witness>620)return stop('evidence');
    if(fifo.length&&t-fifo[0].seen>400)return stop('aged');
    return true;
  }
  function arm(){
    clock.clearTimeout(expiry);
    const end=Math.min(start+6000,witness===null?start+400:witness+620);
    const key=expiry=clock.setTimeout(()=>{
      if(ended||key!==expiry)return;
      if(active(now()))arm();
    },Math.max(1,Math.floor(end-now())+1));
  }
  function pump(){
    if(ended||draining||due!==null||!fifo.length||witness===null)return;
    const t=now();
    if(!active(t))return;
    const remaining=last+spacing-t;
    if(remaining>0){
      const key=due=clock.setTimeout(()=>{
        if(key!==due||ended)return;
        due=null;pump();
      },Math.ceil(remaining));
      return;
    }
    // A late timer never drains more than one item, and a waking timer
    // validates ownership again before touching a waiting item.
    const head=fifo.shift();
    draining=true;last=t;
    try{emit(head.number,t);delivered++;}
    catch{stop('sink');}
    finally{draining=false;}
    if(!ended&&fifo.length)pump();
  }
  function push(number,at){
    const t=now();
    if(!active(t))return false;
    if(number!==count||!Number.isFinite(at)||at<0||
       (previous!==null&&Math.abs(at-previous-ms)>.5))return stop('sequence');
    if(!Number.isSafeInteger(number)||fifo.length*ms>=400)return stop('capacity');
    previous=at;count++;
    fifo.push({number,seen:t});
    peak=Math.max(peak,fifo.length*ms);
    pump();
    return !ended;
  }
  function confirm(){
    const t=now();
    if(!active(t))return false;
    witness=t;
    arm();pump();
    return !ended;
  }
  arm();
  return {push,confirm,cancel:()=>stop('revoked'),close:()=>stop(),
    state:()=>({ended,reason,count,delivered,peak,waiting:fifo.length})};
}
if(typeof module==='object'&&module.exports)module.exports={queue};
else root.AvatarEntryQueue={queue};
})(globalThis);
