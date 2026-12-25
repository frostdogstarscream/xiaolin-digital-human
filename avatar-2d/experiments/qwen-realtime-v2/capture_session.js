// Exactly one microphone graph belongs to a control connection. The browser
// may resolve a permission request after its requesting tab has left the page.
(function(root){
  'use strict';
  const micProcessorCode = `
  class Mic extends AudioWorkletProcessor {
    constructor(options){
      super();
      this.buffer=new Int16Array(options?.processorOptions?.packetMs===100?1600:options?.processorOptions?.packetMs===20?320:640);
      this.index=0;this.ratio=sampleRate/16000;this.left=this.ratio;this.sum=0;this.sq=0;
    }
    sample(value,frame){
      const s=Math.max(-1,Math.min(1,value))*32767;
      this.buffer[this.index++]=s;this.sq+=s*s;
      if(this.index===this.buffer.length){
        const rms=Math.sqrt(this.sq/this.buffer.length);
        const db=rms>0?Math.round(200*Math.log10(rms/32768))/10:-100;
        const size=this.buffer.length;
        this.port.postMessage({pcm:this.buffer.buffer,db,at:frame*1000/sampleRate},[this.buffer.buffer]);
        this.buffer=new Int16Array(size);this.index=0;this.sq=0;
      }
    }
    process(inputs){
      const channel=inputs[0]?.[0];
      if(channel)for(let i=0;i<channel.length;i++){
        let weight=1;
        while(weight>1e-9){
          const take=Math.min(weight,this.left);
          this.sum+=channel[i]*take;this.left-=take;weight-=take;
          if(this.left<1e-9){
            this.sample(this.sum/this.ratio,currentFrame+i+1);this.sum=0;this.left=this.ratio;
          }
        }
      }
      return true;
    }
  }
  class ReplyMeter extends AudioWorkletProcessor {
    constructor(){
      super();this.sq=0;this.count=0;this.window=Math.round(sampleRate*0.02);
    }
    process(inputs){
      const channel=inputs[0]?.[0];
      if(channel)for(let i=0;i<channel.length;i++){
        this.sq+=channel[i]*channel[i];
        if(++this.count===this.window){
          if(this.sq/this.count>=1e-5)this.port.postMessage((currentFrame+i+1-this.count)*1000/sampleRate);
          this.sq=0;this.count=0;
        }
      }
      return true;
    }
  }
  registerProcessor('avatar-mic',Mic);
  registerProcessor('reply-meter',ReplyMeter);
  `;

  // A silent output can switch Chromium to a slower software clock on Windows.
  // Keep this -120 dBFS branch separate from both the uploaded PCM and the video.
  function keepCaptureClock(context,ua){
    if(!/Windows/.test(ua)||!/(Chrome|Chromium)\//.test(ua))return null;
    const tone=context.createOscillator(),level=context.createGain();
    tone.frequency.value=20;level.gain.value=1e-6;
    tone.connect(level);level.connect(context.destination);tone.start();
    return ()=>{tone.stop();tone.disconnect();level.disconnect();};
  }

  // Opt-in browser diagnostics. Wall-clock delivery and audio graph time are
  // separate domains. No audio, text, session or response identifier is exported.
  class WakeDelivery {
    #events=[];
    #job=null;
    #pending=null;
    #dropped=0;
    clear(){
      this.#pending=null;this.#job=null;this.#events=[];this.#dropped=0;
    }
    #retire(reason){
      const job=this.#job;
      if(!job)return;
      const {firstMs,secondMs,doneMs}=job;
      this.#events.push({firstMs,secondMs,doneMs,reason,
        firstMinusDoneMs:firstMs!=null&&doneMs!=null?firstMs-doneMs:null});
      if(this.#events.length>16){this.#events.shift();this.#dropped++;}
      this.#job=null;
    }
    #advance(wall){
      const job=this.#job;
      if(!job)return false;
      if(!Number.isFinite(wall)||wall<job.last){
        this.#retire('clock');return false;
      }
      // A diagnostic lifetime only. Never extend the latency acceptance window.
      if(wall>job.until){
        this.#retire('expired');return false;
      }
      job.last=wall;
      return true;
    }
    event(event,clock,wall){
      const {type,response_id:id}=event;
      if(['ready','avatar_changed','provider_stopped'].includes(type)){
        this.clear();return;
      }
      this.#advance(wall);
      if(['interrupted','error','speech_started','speech_stopped','wake_detected'].includes(type)||
          (type==='wake_state'&&['off','waiting','checking'].includes(event.state))){
        this.#retire('cancelled');this.#pending=null;return;
      }
      if(type==='response_started'){
        this.#retire('replaced');
        this.#pending=typeof id==='string'&&id.length>0&&id.length<=256?id:null;
        return;
      }
      if(type==='playing'){
        if(this.#pending===null||id!==this.#pending)return;
        this.#pending=null;
        if(event.timing?.source!=='welcome'||event.timing.filler||
           !Number.isFinite(clock)||clock<0||!Number.isFinite(wall)||wall<0)return;
        this.#job={id,clock,wall,last:wall,until:wall+8000,
          firstMs:null,secondMs:null,doneMs:null,firstClock:null};
      }else if(type==='playback_done'){
        if(this.#pending===id)this.#pending=null;
        const job=this.#job;
        if(!job||job.id!==id||job.doneMs!=null)return;
        job.doneMs=Math.round(wall-job.wall);
        job.until=Math.min(job.until,wall+2500);
        if(job.secondMs!=null)this.#retire('observed');
      }
    }
    output(at,wall){
      const job=this.#job;
      if(!job||job.secondMs!=null||!Number.isFinite(at)||at<job.clock||
          !this.#advance(wall))return;
      if(job.firstMs===null){
        job.firstClock=at;job.firstMs=Math.round(wall-job.wall);
      }else if(at>job.firstClock){
        job.secondMs=Math.round(wall-job.wall);
        if(job.doneMs!==null)this.#retire('observed');
      }
    }
    read(wall=performance.now()){
      this.#advance(wall);
      const job=this.#job;
      return {events:this.#events.map(v=>({...v})),dropped:this.#dropped,
        pending:job?{firstMs:job.firstMs,secondMs:job.secondMs,doneMs:job.doneMs}:null};
    }
  }

  class TurnLatency {
    constructor(report){
      this.history=[];this.report=report;this.reset();
    }
    reset(){
      this.lastVoice=null;this.end=null;this.stop=null;this.reply=null;this.doneAt=null;
    }
    input(db,at,floor,wall=at){
      if(db>=floor&&Number.isFinite(at)){this.lastVoice=at;this.lastWall=wall;}
    }
    event(event,now,wall=now){
      if(this.wakeDelivery)safely(()=>this.wakeDelivery.event(event,now,wall));
      const kind=event.type;
      if(kind==='interrupted'&&event.source==='voice'&&event.followup===true){
        // Local command recognition can finish after the new question did.
        // Retire the old output, keeping only the latest mic boundary.
        const last=this.lastVoice;
        this.reset();
        this.lastVoice=last;
      }else if(['ready','interrupted','provider_stopped','avatar_changed','error'].includes(kind)||
         (kind==='wake_state'&&['off','waiting'].includes(event.state))){
        this.reset();
      }else if(kind==='speech_started'){
        this.reply=null;this.end=null;
      }else if(kind==='speech_stopped'||(kind==='wake_state'&&event.state==='checking')){
        // Freeze the input time before any reply echo can reach the microphone.
        this.end=this.lastVoice!=null&&wall-this.lastWall<=5000?this.lastVoice:null;
        this.endWall=this.lastWall;this.stopWall=wall;
        this.lastVoice=null;this.reply=null;this.stop=now;
      }else if(kind==='response_started'){
        this.reply={id:event.response_id,start:now};this.doneAt=null;
      }else if(kind==='playing'&&event.response_id===this.reply?.id){
        const info=event.timing;
        if(!info||info.filler||(info.tool_used&&!info.verified_reply)||!['voice','wake_question','welcome'].includes(info.source)||this.end==null){
          this.reset();return;
        }
        this.reply.info=info;this.reply.noticeWall=wall;
        this.reply.server=Math.round(event.pcm_to_play_ms);
        this.finish();
      }else if(kind==='playback_done'&&event.response_id===this.reply?.id){
        this.doneAt=now;
      }
    }
    output(at,wall=at){
      if(this.wakeDelivery)safely(()=>this.wakeDelivery.output(at,wall));
      const r=this.reply;
      if(!r||r.first!=null||at<r.start||this.end==null||at<this.end)return;
      if(this.doneAt!=null&&at>this.doneAt+500){this.reset();return;}
      r.first=at;r.firstWall=wall;
      this.finish();
    }
    finish(){
      const r=this.reply;
      if(!r?.info||r.first==null)return;
      const row={...r.info,pcm_to_play_ms:r.server,voice_to_remote_ms:Math.round(r.firstWall-this.endWall),
        audio_clock_ms:Math.round(r.first-this.end),response_id:r.id,tail_to_stop_ms:Math.round(this.stopWall-this.endWall),
        play_notice_to_sound_ms:Math.round(r.firstWall-r.noticeWall)};
      this.reset();
      this.history.push(row);
      if(this.history.length>200)this.history.shift();
      const values=this.history.filter(x=>x.model===row.model&&x.avatar_id===row.avatar_id&&x.source===row.source&&x.turn_mode===row.turn_mode&&x.vad_ms===row.vad_ms&&!!x.tool_used===!!row.tool_used)
        .map(x=>x.voice_to_remote_ms).sort((a,b)=>a-b);
      const n=values.length;
      this.report(row,{n,median:Math.round((values[(n-1)>>1]+values[n>>1])/2),p95:values[Math.ceil(n*0.95)-1]});
    }
  }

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
    async openGraph(mic,packetMs){
      if(!mic.active())return false;
      const context=mic.context=new AudioContext();
      await context.resume();
      if(!mic.active())return false;
      const source=mic.source=context.createMediaStreamSource(mic.stream);
      const url=URL.createObjectURL(new Blob([micProcessorCode],{type:'text/javascript'}));
      try{await context.audioWorklet.addModule(url);}finally{URL.revokeObjectURL(url);}
      if(!mic.active())return false;
      const worklet=mic.worklet=new AudioWorkletNode(context,'avatar-mic',{processorOptions:{packetMs}});
      const silent=mic.silent=context.createGain();
      silent.gain.value=0;
      source.connect(worklet);worklet.connect(silent);silent.connect(context.destination);
      return true;
    }
    attachReplyMeter(mic,video,latency){
      const media=video?.srcObject;
      if(!mic?.active()||mic.remote||!media?.getAudioTracks().length)return;
      try{
        const remote=mic.remote=mic.context.createMediaStreamSource(media);
        const meter=mic.meter=new AudioWorkletNode(mic.context,'reply-meter');
        meter.port.onmessage=({data})=>{
          if(mic.active()&&!video.paused&&!video.muted&&video.volume>0)latency.output(data,performance.now());
        };
        remote.connect(meter);meter.connect(mic.silent);
      }catch{
        // Diagnostics must never prevent playback.
        safely(()=>mic.meter?.disconnect());
        safely(()=>mic.remote?.disconnect());
        mic.meter=mic.remote=null;
      }
    }
    listen(mic,{listening,ready,floor,volume,latency,send}){
      if(!mic.active())return;
      mic.stopClock?.();
      const {context,worklet}=mic;
      const stopClock=keepCaptureClock(context,navigator.userAgent);
      // Keep a single graph across standby. Track both browser events and
      // silent OS interruptions, and release all handlers with this owner.
      let resuming=false,stopped=false;
      const resumeCapture=()=>{
        if(stopped||!mic.active()||!listening()||resuming||
           !['suspended','interrupted'].includes(context.state))return;
        resuming=true;
        context.resume().catch(()=>{}).finally(()=>{resuming=false;});
      };
      context.addEventListener('statechange',resumeCapture);
      document.addEventListener('visibilitychange',resumeCapture);
      const timer=setInterval(resumeCapture,5000);
      mic.stopClock=()=>{
        stopped=true;
        clearInterval(timer);
        document.removeEventListener('visibilitychange',resumeCapture);
        context.removeEventListener('statechange',resumeCapture);
        stopClock?.();
      };
      worklet.port.onmessage=({data:payload})=>{
        if(stopped||!mic.active())return;
        if(typeof payload?.db==='number')volume(payload.db);
        if(!listening()||!ready()||!payload?.pcm)return;
        const now=performance.now();
        if(mic.lastPacket!=null){
          mic.intervals.push(now-mic.lastPacket);
          if(mic.intervals.length>250)mic.intervals.shift();
        }
        mic.lastPacket=now;
        latency.input(payload.db,payload.at,floor(),now);
        send(payload.pcm);
      };
      resumeCapture();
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

  Object.assign(CaptureSession,{micProcessorCode,TurnLatency,keepCaptureClock,WakeDelivery});
  if(typeof module!=='undefined'&&module.exports)module.exports=CaptureSession;
  else root.AvatarCaptureSession=CaptureSession;
})(globalThis);
