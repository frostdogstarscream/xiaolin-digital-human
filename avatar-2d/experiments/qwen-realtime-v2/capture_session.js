// Exactly one microphone graph belongs to a control connection. The browser
// may resolve a permission request after its requesting tab has left the page.
(function(root){
  'use strict';
  function safely(fn){try{fn();}catch{/* A disconnected node must not block track cleanup. */}}
  function stopTracks(stream){
    for(const track of stream?.getTracks()||[])safely(()=>track.stop());
  }
  function dispose(mic){
    mic.finishWait?.(false);
    safely(()=>mic.stopClock?.());
    for(const track of mic.stream?.getTracks()||[]){
      safely(()=>track.removeEventListener('ended',mic.onEnded));
    }
    stopTracks(mic.stream);
    for(const node of [mic.meter,mic.remote,mic.worklet,mic.source,mic.silent]){
      if(node?.port)node.port.onmessage=null;
      safely(()=>node?.disconnect());
    }
    safely(()=>mic.context?.close().catch(()=>{}));
  }

  class CaptureSession{
    constructor(){
      this.current=null;
      this.sequence=0;
    }
    start({owner,connected,acquire,prepare,ended}){
      if(this.current?.owner===owner&&this.current.active())return this.current.task;
      this.stop();
      const mic={owner,id:++this.sequence,intervals:[],ready:false};
      this.current=mic;
      mic.active=()=>this.current===mic&&connected();
      mic.onEnded=()=>{
        if(!mic.active())return;
        this.stop();
        ended(mic);
      };
      mic.task=(async()=>{
        try{
          const stream=await acquire();
          if(!mic.active()){
            stopTracks(stream);
            return;
          }
          mic.stream=stream;
          const tracks=stream.getAudioTracks();
          if(!tracks.length||tracks.every(track=>track.readyState==='ended')){
            throw Error('未找到可用的麦克风');
          }
          for(const track of tracks)track.addEventListener('ended',mic.onEnded);
          await prepare(mic);
          if(mic.active())mic.ready=true;
        }catch(reason){
          if(mic.active()){
            this.stop();
            throw reason;
          }
        }finally{
          if(this.current===mic&&!mic.active())this.stop();
        }
      })();
      return mic.task;
    }
    waitForReady(mic,request,timeout=7000){
      if(!mic.active())return Promise.resolve(false);
      return new Promise((resolve,reject)=>{
        const timer=setTimeout(()=>finish(false,Error('唤醒监听启动超时')),timeout);
        function finish(ok,reason){
          clearTimeout(timer);
          mic.finishWait=null;
          if(reason)reject(reason);
          else resolve(ok&&mic.active());
        }
        mic.finishWait=finish;
        try{request(mic.id);}catch(reason){finish(false,reason);}
      });
    }
    acknowledge(id){
      const mic=this.current;
      if(!mic?.active()||!mic.finishWait||id!==mic.id)return false;
      mic.finishWait(true);
      return true;
    }
    stop(){
      const mic=this.current;
      this.current=null;
      if(mic)dispose(mic);
    }
  }

  if(typeof module!=='undefined'&&module.exports)module.exports=CaptureSession;
  else root.AvatarCaptureSession=CaptureSession;
})(globalThis);
