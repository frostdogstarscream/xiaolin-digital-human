// One receiver per kind in this app. Compare only the same SSRC and track.
(function(root){
  // Same SSRC and relay protocol do not imply the same selected ICE pair.
  // Keep identifiers off the serialized snapshot and the feedback channel.
  const selections=new WeakMap();
  function sameSelection(a,b){
    const x=selections.get(a),y=selections.get(b);
    if(x===null||y===null||a?.route_id!==b?.route_id)return false;
    return !x||!y?x===y:x.every((v,i)=>v===y[i]);
  }
  function snapshot(stats, presented){
    const row={presented};
    for(const v of stats.values()){
      if(v.type==='transport' && v.selectedCandidatePairId){
        const pair=stats.get(v.selectedCandidatePairId);
        const local=pair?.localCandidateId&&stats.get(pair.localCandidateId);
        const changed=v.selectedCandidatePairChanges;
        const ambiguous=selections.has(row)||!pair||
          (pair.id!=null&&pair.id!==v.selectedCandidatePairId)||
          (changed!=null&&(!Number.isSafeInteger(changed)||changed<0));
        selections.set(row,ambiguous?null:[v.id,v.selectedCandidatePairId,
          pair?.localCandidateId,pair?.remoteCandidateId,changed]);
        if(local?.candidateType==='relay'){
          if(local.relayProtocol==='udp')row.route_id=2;
          if(['tcp','tls'].includes(local.relayProtocol))row.route_id=3;
        }else if(local?.protocol==='udp'&&local.candidateType)row.route_id=1;
        if(Number.isFinite(pair?.currentRoundTripTime))row.rtt_ms=Math.round(1000*pair.currentRoundTripTime);
      }
      if(v.type!=='inbound-rtp'||!['video','audio'].includes(v.kind))continue;
      if(!row[v.kind]||v.bytesReceived>row[v.kind].bytesReceived)row[v.kind]=v;
    }
    return row;
  }

  function measure(a,b){
    const out={};
    if(!a||!b?.video||!sameSelection(a,b))return null;
    if(b.rtt_ms!=null)out.rtt_ms=b.rtt_ms;
    for(const kind of ['video','audio']){
      const x=a[kind],y=b[kind];
      if(!x||!y||!x.id||x.id!==y.id||!Number.isSafeInteger(x.ssrc)||x.ssrc<0||
         x.ssrc!==y.ssrc||!Number.isFinite(x.timestamp)||!Number.isFinite(y.timestamp)){
        if(kind==='video')return null;
        continue;
      }
      const ms=Math.round(y.timestamp-x.timestamp);
      if(ms<250||ms>4000)return null;
      const diff=k=>Number.isFinite(y[k])&&Number.isFinite(x[k])?y[k]-x[k]:NaN;
      const put=(name,val)=>{if(Number.isFinite(val)&&val>=0)out[name]=Math.round(val);};
      put(kind+'_received',diff('packetsReceived'));
      put(kind+'_lost',Math.max(0,diff('packetsLost')));
      put(kind+'_kbps',8*diff('bytesReceived')/ms);
      put(kind+'_jitter_ms',1000*y.jitter);
      const n=diff('jitterBufferEmittedCount');
      if(n>0)put(kind+'_buffer_ms',1000*diff('jitterBufferDelay')/n);
      if(kind==='video'){
        out.window_ms=ms;
        for(const k of ['framesReceived','framesDecoded','framesDropped','keyFramesDecoded','nackCount','pliCount','freezeCount'])put(k,diff(k));
        put('decoded_fps',diff('framesDecoded')*1000/ms);
        put('freeze_ms',diff('totalFreezesDuration')*1000);
        put('presented_fps',(b.presented-a.presented)*1000/ms);
      }else{
        // Only compare playout timestamps after both tracks have cleared
        // the identity and time checks. A replacement has no baseline yet.
        const audio=y.estimatedPlayoutTimestamp,video=b.video.estimatedPlayoutTimestamp;
        if(Number.isFinite(audio)&&Number.isFinite(video)&&audio>0&&video>0)
          put('av_estimate_ms',Math.abs(audio-video));
      }
    }
    return out;
  }

  const {recoveryPlan,idle,observeBuffer,receiverHint} = typeof module==='object' && module.exports
    ? require('./rtc_transport.js') : root.AvatarTransport;

  // An isolated validation peer can record receiver queues from the stats
  // already read by the monitor. Never modify the receiver from this path.
  // Gaps between consecutive video callbacks, measured on the *same*
  // pair of submitted frames. Independent window maxima may refer to two
  // different pairs. Never transmit absolute times or media identifiers.
  function framePairs(){
    let number,submitted,received,callbacks=0,intervals=0,invalid=0,gaps=0,events=[];
    function reset(){
      number=submitted=received=undefined;
      callbacks=intervals=invalid=gaps=0;
      events=[];
    }
    function observe(meta){
      ++callbacks;
      const n=meta.presentedFrames, p=meta.presentationTime, r=meta.receiveTime;
      if(!Number.isSafeInteger(n)||n<1||!Number.isFinite(p)||p<0){
        ++invalid;
        number=submitted=received=undefined;
        return;
      }
      const rx=Number.isFinite(r)&&r>=0&&r<=p?r:undefined;
      if(number!==undefined){
        const step=n-number, delta=Math.round((p-submitted)*1000);
        if(step<=0||step>100000||delta<=0||delta>60000000){
          ++invalid;
        }else{
          ++intervals;
          if(delta>=120000){
            ++gaps;
            if(events.length<8){
              const inbound=Math.round((rx-received)*1000);
              const processing=meta.processingDuration;
              const decode=Number.isFinite(processing)&&processing>=0&&processing<=60?
                Math.round(processing*1000000):null;
              // A skipped callback is not evidence of network loss. No
              // comparison across a skip or a missing/reversed receive time.
              const same=step===1&&Number.isFinite(inbound)&&inbound>=0&&inbound<=60000000;
              events.push([callbacks,step,delta,same?inbound:null,decode]);
            }
          }
        }
      }
      number=n;submitted=p;received=rx;
    }
    function read(){
      const data={callbacks,intervals,invalid,gaps,overflow:gaps-events.length,events};
      // Retain one predecessor across a healthy one-second boundary.
      callbacks=intervals=invalid=gaps=0;
      events=[];
      return data;
    }
    return {observe,read,reset};
  }
  const playoutPeers=new WeakSet(),pairPeers=new WeakSet();
  function tracePlayout(pc,enablePairs=false){
    playoutPeers.add(pc);
    if(enablePairs===true)pairPeers.add(pc);
  }
  // Sum the same rounded deltas as the individual rows, including those we
  // cannot send. Never join different streams or bridge an unobserved interval.
  // This checkpoint is local to a single watch() binding. Only the four
  // numeric fields on row cross the validation socket.
  function recordFreezes(previous,prior,current,row,writable){
    const a=prior?.video,b=current?.video;
    const seq=row.playout_sequence;
    if(!a?.id||a.id!==b?.id||!Number.isSafeInteger(a.ssrc)||a.ssrc<0||a.ssrc!==b.ssrc||
       !Number.isFinite(a.timestamp)||!Number.isFinite(b.timestamp)||
       b.timestamp-a.timestamp<250||b.timestamp-a.timestamp>4000||
       !Number.isSafeInteger(a.freezeCount)||!Number.isSafeInteger(b.freezeCount)||
       a.freezeCount<0||b.freezeCount<a.freezeCount||
       !Number.isFinite(a.totalFreezesDuration)||!Number.isFinite(b.totalFreezesDuration)||
       a.totalFreezesDuration<0||b.totalFreezesDuration<a.totalFreezesDuration||
       row.freezeCount!==b.freezeCount-a.freezeCount||row.freezeCount>10000||
       row.freeze_ms!==Math.round(1000*(b.totalFreezesDuration-a.totalFreezesDuration))||
       row.freeze_ms>60000||!Number.isSafeInteger(seq)||seq<2||seq>10000000)return null;
    const start=previous?.last===a&&previous.sequence+1===seq?previous:null;
    const next={
      last:b,sequence:seq,first:start?.first??seq,
      count:(start?.count??0)+row.freezeCount,
      duration:(start?.duration??0)+row.freeze_ms,
      withheld:(start?.withheld??0)+(writable?0:1)
    };
    if(writable)Object.assign(row,{freeze_first:next.first,freeze_total:next.count,
      freeze_total_ms:next.duration,feedback_withheld:next.withheld});
    return next;
  }
  function playoutWindow(a,b,stats){
    const out={};
    for(const kind of ['audio','video']){
      const x=a?.[kind],y=b?.[kind];
      if(!x||!y||!x.id||x.id!==y.id||!Number.isSafeInteger(x.ssrc)||x.ssrc!==y.ssrc||
         !Number.isFinite(x.timestamp)||!Number.isFinite(y.timestamp)||
         y.timestamp-x.timestamp<250||y.timestamp-x.timestamp>4000)continue;
      const count=key=>Number.isSafeInteger(x[key])&&Number.isSafeInteger(y[key])&&
        x[key]>=0&&y[key]>=x[key]?y[key]-x[key]:null;
      const n=count('jitterBufferEmittedCount');
      if(n!=null)out[kind+'_emitted']=n;
      if(n>0){
        for(const [field,suffix]of [['jitterBufferDelay','buffer'],['jitterBufferTargetDelay','target'],
                                    ['jitterBufferMinimumDelay','minimum']]){
          if(!Number.isFinite(x[field])||!Number.isFinite(y[field])||x[field]<0||y[field]<x[field])continue;
          const us=Math.round(1e6*(y[field]-x[field])/n);
          if(Number.isSafeInteger(us)&&us<=60000000)out[kind+'_'+suffix+'_us']=us;
        }
      }
      if(kind==='audio'){
        const clock=x.codecId&&x.codecId===y.codecId?stats.get(y.codecId)?.clockRate:null;
        if(Number.isSafeInteger(clock)&&clock>0&&clock<=192000)out.audio_clock_hz=clock;
        for(const [name,field]of [['concealed','concealedSamples'],['silent','silentConcealedSamples'],
            ['removed','removedSamplesForAcceleration'],['inserted','insertedSamplesForDeceleration']]){
          const v=count(field);
          if(v!=null)out['audio_'+name]=v;
        }
        if(out.audio_concealed==null||out.audio_silent>out.audio_concealed)delete out.audio_silent;
      }
    }
    return out;
  }

  // Independent of the stats deadline. Only trial peers share a stall
  // retry deadline within this watcher. No peer, track or measurement crosses.
  const stallPeers=new WeakSet();
  function protectStall(pc){stallPeers.add(pc);}
  // An unanswered getStats must not hold the monitor (or another peer)
  // indefinitely. Only the transport's validation flag opts a peer in.
  const protectedPeers=new WeakMap();
  function protectStats(pc){
    if(!protectedPeers.has(pc))protectedPeers.set(pc,{pending:0,timeouts:0,skips:0});
  }
  function readStats(pc,state,request){
    // Browser promises cannot be cancelled. Permit a replacement for a
    // stuck request, but bound the number of unresolved promises per peer.
    if(state.pending>=2){
      state.skips++;
      return null;
    }
    state.pending++;
    return new Promise(resolve=>{
      const started=performance.now();
      let settled=false;
      function finish(value,expired){
        if(settled)return;
        settled=true;
        clearTimeout(timer);
        if(expired)state.timeouts++;
        resolve(expired?null:value);
      }
      const timer=setTimeout(()=>finish(null,true),1500);
      request.cancel=()=>finish(null,false);
      function complete(value){
        state.pending--;
        finish(value,performance.now()-started>=1500);
      }
      try{Promise.resolve(pc.getStats()).then(complete,()=>complete(null));}
      catch{complete(null);}
    });
  }
  // Compositor submissions and JS callbacks share the page's clock, not
  // the (possibly delayed) inbound-rtp timestamp. Neither counts panel scans.
  // Only the label reads these counters. Leave feedback and recovery untouched.
  function displayWindow(){
    let prior,latest,count=0,bad=false;
    function reset(){prior=latest=undefined;count=0;bad=false;}
    function observe(n){
      if(!Number.isSafeInteger(n)||n<1){
        bad=true;
        latest=undefined;
        return;
      }
      if(latest!==undefined&&n<=latest)bad=true;
      latest=n;
      count++;
    }
    function read(snap,now,playing,source){
      const v=snap?.video;
      if(!playing||!Number.isFinite(now)||now<0||!v?.id||
          !Number.isSafeInteger(v.ssrc)||v.ssrc<0||latest===undefined){
        reset();
        return null;
      }
      const prev=prior,callbacks=count,invalid=bad;
      prior={at:now,submitted:latest,id:v.id,ssrc:v.ssrc,route:snap.route_id,source};
      count=0;bad=false;
      if(!prev||invalid||prev.id!==v.id||prev.ssrc!==v.ssrc||
          prev.route!==snap.route_id||prev.source!==source)return null;
      const ms=now-prev.at,submitted=latest-prev.submitted;
      if(ms<250||ms>4000||submitted<callbacks||submitted*1000>500*ms||
          (!callbacks&&submitted))return null;
      return {ms,submitted,callbacks};
    }
    return {observe,read,reset};
  }

  function displayLabel(sample){
    const rate=n=>sample?(1000*n/sample.ms).toFixed(1):'—';
    return '提交 '+rate(sample?.submitted)+' fps · 回调 '+rate(sample?.callbacks)+' fps';
  }

  // Local diagnostics only. These are means over emitted samples, never
  // estimates of lip sync or a reason to rebind, reconnect or skip audio.
  function residualDelay(){
    let armed=false,route=0,count=0,duration=0,last=0;
    function reset(){armed=false;route=0;count=duration=last=0;}
    const valid=n=>Number.isSafeInteger(n)&&n>=0&&n<=1e10;
    function observe(row,sequence){
      if(!row||!valid(sequence)||!sequence||![1,2,3].includes(row.route_id)||
         !valid(row.window_ms)||row.window_ms<500||row.window_ms>1800||
         !valid(row.freezeCount)||!valid(row.freeze_ms)){reset();return;}
      if(sequence!==last+1||row.route_id!==route)reset();
      last=sequence;
      route=row.route_id;
      if(row.freezeCount||row.freeze_ms){
        armed=true;count=duration=0;return;
      }
      if(!armed)return;
      const {video_buffer_ms:video,audio_buffer_ms:audio}=row;
      if(!valid(video)||!valid(audio)||!valid(row.framesDecoded)||!row.framesDecoded||video<240){
        reset();return;
      }
      count++;duration+=row.window_ms;
      if(count>=3&&duration>=2500)return {video,audio,duration};
    }
    return {reset,observe};
  }

  function residualLabel(reading){
    return reading?'冻结后平均缓冲  视频 '+reading.video+' ms · 音频 '+reading.audio+' ms':'';
  }

  // For the local label only. Use the counters from this poll without
  // changing the media_metrics schema, recovery conditions or sampling rate.
  function concealmentLabel({audio_clock_hz:hz,audio_concealed:samples}){
    if(hz==null||samples==null)return '—';
    if(samples>0&&samples*1000<hz)return '<1';
    return String(Math.round(1000*samples/hz));
  }

  function watch(demo,video,label,onStall,conversationOwner){
    // A browser stats promise may never settle. Permit a different
    // conversation to start, with at most two unresolved reads per peer.
    const polls=new WeakMap();
    let guarded=false,priorRole,retryAfter=-Infinity,sameOwner;
    function captureOwner(){
      const {ws,session,avatarId}=demo;
      const current=conversationOwner?.();
      return ()=>ws===demo.ws&&session===demo.session&&avatarId===demo.avatarId&&(!current||current());
    }
    let last=null,active=null,channel=null,shown,cb,frames,display,epoch=0;
    let paired=null,recovery=recoveryPlan(),meter=false,meterSequence=0,freezeCheckpoint=null;
    let delayed=null,source,delayRole;
    function bind(pc){
      if(active)observeBuffer(active,null,false);
      const pending=polls.get(active);
      if(pending)for(const request of pending){
        if(request.cancel){
          request.cancel();
          pending.delete(request);
        }
      }
      if(cb!=null)video.cancelVideoFrameCallback?.(cb);
      const current=++epoch;
      last=null;active=pc;channel=pc?demo.ws:null;shown=undefined;
      paired=pairPeers.has(pc)?framePairs():null;
      meter=playoutPeers.has(pc);meterSequence=0;freezeCheckpoint=null;
      delayed=meter?residualDelay():null;source=undefined;delayRole=undefined;
      frames=(typeof module==='object' && module.exports ? require('./rtc_transport.js') : root.AvatarTransport).frameStats();
      recovery=recoveryPlan(!!demo.checkRoute);
      guarded=stallPeers.has(pc);
      sameOwner=pc?captureOwner():null;
      if(pc){
        // A null binding can be just a visibility change. Keep the deadline
        // through it, but never transfer one between roles or unnamed peers.
        const boundRole=guarded?demo.avatarId:undefined;
        const named=typeof boundRole==='string'&&boundRole.length>0;
        if(!named||boundRole!==priorRole)retryAfter=-Infinity;
        priorRole=named?boundRole:undefined;
      }
      display=displayWindow();
      label.textContent='';
      function frame(_,meta){
        if(current!==epoch||active!==pc||demo.pc!==pc||demo.ws!==channel||!sameOwner())return;
        frames.observe(meta);
        if(paired){
          try{paired.observe(meta);}catch{paired.reset();}
        }
        shown=meta.presentedFrames;
        display.observe(shown);
        cb=video.requestVideoFrameCallback(frame);
      }
      if(pc)cb=video.requestVideoFrameCallback?.(frame);
    }
    function discard(pc){
      last=null;frames.reset();display.reset();paired?.reset();delayed?.reset();
      freezeCheckpoint=null;recovery.reset();label.textContent='';
      observeBuffer(pc,null,false);
    }
    function suspend(){bind(null);}
    document.addEventListener('visibilitychange',suspend);
    const timer=setInterval(async()=>{
      const pc=demo.pc;
      if(!pc||pc.connectionState!=='connected'||document.hidden){
        if(active)bind(null);
        label.textContent='';
        return;
      }
      if(pc!==active||demo.ws!==channel||!sameOwner())bind(pc);
      let pending=polls.get(pc);
      if(!pending)polls.set(pc,pending=new Set());
      for(const previous of pending)if(previous.sameOwner())return;
      if(pending.size>=2)return;
      const request={sameOwner};
      pending.add(request);
      if(meter)meterSequence++;
      const guard=protectedPeers.get(pc);
      const current=epoch;
      const owned=()=>current===epoch&&demo.pc===pc&&pc===active&&demo.ws===channel&&sameOwner()&&
        !document.hidden&&pc.connectionState==='connected';
      try{
        const data=guard?await readStats(pc,guard,request):await pc.getStats();
        if(!owned())return;
        if(!data){
          // Discard the incomplete window, including frame-gap samples.
          // Missing telemetry is not a decode stall. After two stuck reads,
          // keep the independent standby route check alive without a new read.
          discard(pc);
          if(guard && guard.pending>=2)demo.checkRoute?.();
          return;
        }
        const snap=snapshot(data,shown);
        if(last&&!sameSelection(last,snap))discard(pc);
        const rates=display.read(snap,performance.now(),!(video.paused||video.ended),video.srcObject);
        const row=measure(last,snap);
        if(guard && row){
          row.stats_timeouts=guard.timeouts;
          row.stats_skips=guard.skips;
        }
        const hasReceiveGap=frames.hasReceiveGap;
        const timing=frames.read();
        if(row)Object.assign(row,timing);
        const prior=last;
        last=snap;
        const playing=video.paused||video.ended?null:row;
        if(paired){
          if(!playing||!prior?.video?.id||prior.video.id!==snap.video?.id||
             !Number.isSafeInteger(prior.video.ssrc)||prior.video.ssrc!==snap.video?.ssrc||
             prior.route_id!==snap.route_id)paired.reset();
          else row.frame_pairs=paired.read();
        }
        const quiet=idle(demo);
        recovery.observe(playing,performance.now(),quiet,retryAfter);
        if(demo.checkRoute&&row&&snap.route_id)row.route_id=snap.route_id;
        if(meter&&row){
          // A failed optional reading must not suppress normal feedback.
          Object.assign(row,{playout_meter:1,playout_epoch:current,playout_sequence:meterSequence,
                             playout_idle:+quiet,playout_playing:+!!playing});
          try{Object.assign(row,playoutWindow(prior,snap,data));}catch{}
          const before=receiverHint?.(pc);
          if(before!=null)row.playout_before_ms=before;
        }
        observeBuffer(pc,playing,quiet,!!demo.checkRoute);
        if(meter&&row){
          const after=receiverHint?.(pc);
          if(after!=null)row.playout_after_ms=after;
        }
        if(demo.checkRoute && row){
          demo.checkRoute();
          if(!owned())return;
        }
        // Only the isolated playout meter has this local state. The
        // observation must never change the WebSocket payload or recovery.
        let delayLabel='';
        if(delayed){
          try{
            const same=playing&&delayRole===demo.avatarId&&source===video.srcObject&&prior.route_id===snap.route_id&&
              ['audio','video'].every(k=>prior[k]?.id&&prior[k].id===snap[k]?.id&&
                Number.isSafeInteger(prior[k].ssrc)&&prior[k].ssrc>=0&&prior[k].ssrc===snap[k].ssrc);
            source=video.srcObject;delayRole=demo.avatarId;
            delayLabel=residualLabel(delayed.observe(same?row:null,meterSequence));
          }catch{delayed.reset();}
        }
        if(!row){freezeCheckpoint=null;label.textContent='';return;}
        const videoStatus=row.framesDecoded===0?(row.video_received==null?'未解码':row.video_received?'收到包但未解码':'未收到视频'):'';
        label.textContent=['解码 '+(row.decoded_fps??'—')+' fps',displayLabel(rates),
          '往返 '+(row.rtt_ms??'—')+' ms','视频丢包 '+(row.video_lost??'—'),videoStatus,delayLabel].filter(Boolean).join(' · ');
        if(demo.checkRoute){
          const path=['探测中','UDP 直连','TURN/UDP','TURN/TCP'][row.route_id||0];
          let concealed='—';
          try{concealed=concealmentLabel(meter?row:playoutWindow(prior,snap,data));}catch{}
          const arrival=hasReceiveGap?row.receive_gap_ms:'—';
          label.textContent=path+' · '+label.textContent+' · 实收视频 '+(row.video_kbps??'—')+
            ' kbps · 接收间隔 '+arrival+' ms · 视频冻结 '+(row.freeze_ms??'—')+
            ' ms · 音频丢包 '+(row.audio_lost??'—')+' · 音频补偿 '+concealed+' ms';
        }
        const writable=demo.ws?.readyState===1&&demo.ws.bufferedAmount<16384;
        if(meter){
          // Observability must never keep the original feedback from being sent.
          try{freezeCheckpoint=recordFreezes(freezeCheckpoint,prior,snap,row,writable);}
          catch{freezeCheckpoint=null;}
        }
        if(writable)demo.ws.send(JSON.stringify({type:'media_metrics',metrics:row}));
        if(row.recover_stream&&video.srcObject&&owned()){
          // Keep the same tracks, peer, WebSocket and mic. Rebind the pair
          // together to restart presentation without changing playout delay.
          video.srcObject=new MediaStream(video.srcObject.getTracks());
          video.play().catch(()=>{
            if(owned())document.querySelector('#sound-prompt')?.classList.remove('hidden');
          });
        }else if(row.reconnect_idle&&onStall&&owned()){
          if(guarded&&priorRole)retryAfter=performance.now()+60000;
          onStall();
        }
      }catch{
        if(owned())discard(pc);
      }finally{
        pending.delete(request);
      }
    },1000);
    return ()=>{clearInterval(timer);document.removeEventListener('visibilitychange',suspend);bind(null);};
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
  if(typeof module==='object'&&module.exports)module.exports={displayWindow,displayLabel,residualDelay,residualLabel,framePairs,measure,snapshot,trialBuffer,recoveryPlan,idle,watch,protectStats,protectStall,tracePlayout,playoutWindow};
  else root.AvatarPerformance={watch,trialBuffer,measure,snapshot,protectStats,protectStall,tracePlayout};
})(globalThis);
