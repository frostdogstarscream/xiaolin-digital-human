'use strict';

// Used only on the disposable 6445 validation page. No message bodies,
// addresses, ports, close reasons or media leave this observer.
function observeHandoff() {
  if (location.origin!=='https://127.0.0.1:6445' || window!==top) return;
  const Orig=window.WebSocket;
  const now=()=>Math.round(performance.now());
  const tcp=()=>window.trialEvents?.find(e=>!e.probe && e.selected==='tcp');
  const request=JSON.stringify({type:'release_standby'});
  window.WebSocket=class extends Orig{
    constructor(...args){
      super(...args);
      if (new URL(this.url).pathname!=='/ws') return;
      const previous=tcp();
      if (previous?.closedMs) previous.wsNextMs??=now();
      let requested;
      const send=this.send.bind(this);
      this.send=value=>{
        if(value===request){
          requested=tcp();
          if(requested){
            requested.releaseMs??=now();
            requested.requestCount=(requested.requestCount||0)+1;
          }
        }
        return send(value);
      };
      this.addEventListener('close',e=>{
        if(!requested)return;
        requested.confirmed=e.code===4012 && e.wasClean===true;
        requested.ackMs=now();
      });
    }
  };
  document.addEventListener('DOMContentLoaded',()=>{
    const v=document.getElementById('avatar');
    if(!v?.requestVideoFrameCallback)return;
    function frame(_,m){
      const events=window.trialEvents;
      const target=events?.filter(x=>!x.probe).at(-1);
      if(target && !target.closedMs && window.qwenDemo?.pc?.connectionState==='connected'){
        const at=now();
        target.firstCallback??=at;
        target.lastCallback=at;
        if(Number.isFinite(m.presentationTime)){
          target.firstPresent??=Math.round(m.presentationTime);
          target.lastPresent=Math.round(m.presentationTime);
        }
      }
      v.requestVideoFrameCallback(frame);
    }
    v.requestVideoFrameCallback(frame);
  });
}
module.exports={observeHandoff};
