// One receiver per kind in this app. Compare only the same SSRC and track.
(function(root){
  function snapshot(stats, presented){
    const row={presented};
    for(const v of stats.values()){
      if(v.type==='transport' && v.selectedCandidatePairId){
        const pair=stats.get(v.selectedCandidatePairId);
        if(Number.isFinite(pair?.currentRoundTripTime))row.rtt_ms=Math.round(1000*pair.currentRoundTripTime);
      }
      if(v.type!=='inbound-rtp'||!['video','audio'].includes(v.kind))continue;
      if(!row[v.kind]||v.bytesReceived>row[v.kind].bytesReceived)row[v.kind]=v;
    }
    return row;
  }

  function measure(a,b){
    const out={};
    if(!a||!b?.video)return null;
    if(b.rtt_ms!=null)out.rtt_ms=b.rtt_ms;
    for(const kind of ['video','audio']){
      const x=a[kind],y=b[kind];
      if(!x||!y||x.id!==y.id||x.ssrc!==y.ssrc){
        if(kind==='video')return null;
        continue;
      }
      const ms=Math.round(y.timestamp-x.timestamp);
      if(ms<250||ms>4000)return null;
      const diff=k=>y[k]-x[k];
      const put=(name,val)=>{if(Number.isFinite(val)&&val>=0)out[name]=Math.round(val);};
      put(kind+'_received',diff('packetsReceived'));
      put(kind+'_lost',Math.max(0,diff('packetsLost')));
      put(kind+'_kbps',8*diff('bytesReceived')/ms);
      const n=diff('jitterBufferEmittedCount');
      if(n>0)put(kind+'_buffer_ms',1000*diff('jitterBufferDelay')/n);
      if(kind==='video'){
        out.window_ms=ms;
        for(const k of ['framesReceived','framesDecoded','framesDropped','keyFramesDecoded','nackCount','pliCount','freezeCount'])put(k,diff(k));
        put('decoded_fps',diff('framesDecoded')*1000/ms);
        put('presented_fps',(b.presented-a.presented)*1000/ms);
      }
    }
    return out;
  }

  function watch(demo,video,label){
    let last=null,active=null,busy=false,shown,cb;
    function bind(pc){
      if(cb!=null)video.cancelVideoFrameCallback?.(cb);
      last=null;active=pc;shown=undefined;
      function frame(_,meta){
        if(active!==pc||demo.pc!==pc)return;
        shown=meta.presentedFrames;
        cb=video.requestVideoFrameCallback(frame);
      }
      if(pc)cb=video.requestVideoFrameCallback?.(frame);
    }
    const timer=setInterval(async()=>{
      const pc=demo.pc;
      if(!pc||pc.connectionState!=='connected'||document.hidden){
        if(active)bind(null);
        label.textContent='';
        return;
      }
      if(pc!==active)bind(pc);
      if(busy)return;
      busy=true;
      try{
        const snap=snapshot(await pc.getStats(),shown);
        if(demo.pc!==pc||pc!==active)return;
        const row=measure(last,snap);
        last=snap;
        if(!row)return;
        const videoStatus=row.framesDecoded===0?(row.video_received?'收到包但未解码':'未收到视频'):'';
        label.textContent=['解码 '+(row.decoded_fps??'—')+' fps','呈现 '+(row.presented_fps??'—')+' fps',
          '往返 '+(row.rtt_ms??'—')+' ms','丢包 '+(row.video_lost??'—'),videoStatus].filter(Boolean).join(' · ');
        if(demo.ws?.readyState===1&&demo.ws.bufferedAmount<16384)
          demo.ws.send(JSON.stringify({type:'media_metrics',metrics:row}));
      }catch{last=null;}finally{busy=false;}
    },1000);
    return ()=>{clearInterval(timer);bind(null);};
  }
  // Called by the isolated validation runner only. Both tracks use the same
  // hint and go back to browser control together on loss or a decode stall.
  function trialBuffer(pc,ready){
    if(ready?.validation!==true)throw Error('Validation session required');
    const receivers=pc.getReceivers();
    if(receivers.length!==2||!receivers.every(r=>'jitterBufferTarget' in r)||
        !['audio','video'].every(kind=>receivers.some(r=>r.track.kind===kind)))
      throw Error('Paired buffer hints unavailable');
    const original=receivers.map(r=>r.jitterBufferTarget);
    let active=true,bad=0;
    function restore(){
      if(!active)return;
      active=false;
      receivers.forEach((r,i)=>{try{r.jitterBufferTarget=original[i];}catch{}});
    }
    try{
      for(const r of receivers)r.jitterBufferTarget=40;
    }catch(error){restore();throw error;}
    return {restore,get active(){return active;},observe(row){
      if(!active||!row)return;
      if(row.freezeCount>0||row.framesDecoded===0||row.audio_lost>0){restore();return;}
      const congested=row.rtt_ms>120||row.video_lost>0||row.nackCount>0;
      bad=congested?bad+1:0;
      if(bad>=2)restore();
    }};
  }
  if(typeof module==='object'&&module.exports)module.exports={measure,snapshot,trialBuffer};
  else root.AvatarPerformance={watch,trialBuffer,measure,snapshot};
})(globalThis);
