async () => {
 const pc=window.pc=new RTCPeerConnection({iceServers:[]});
 for(const kind of ['audio','video'])pc.addTransceiver(kind,{direction:'recvonly'});
 const v=document.createElement('video');
 v.muted=true;v.autoplay=true;v.playsInline=true;
 v.id='avatar';document.body.appendChild(v);
 const stream=v.srcObject=new MediaStream();
 const c=document.createElement("canvas");
 c.width=192;c.height=96;
 const draw=c.getContext("2d",{willReadFrequently:true});
 const frames=[],stats=[],energy=[],errors=[];
 window.report={frames,stats,energy,errors};
 sampleClock(()=>pc);
 const ac=window.ac=new AudioContext({sampleRate:48000});
 await ac.resume();
 const analyser=ac.createAnalyser();
 analyser.fftSize=1024;
 const mute=ac.createGain();
 mute.gain.value=0;
 analyser.connect(mute);mute.connect(ac.destination);
 pc.ontrack=({track})=>{
   stream.addTrack(track);
   if(track.kind==='audio'){
    const input=window.input=ac.createMediaStreamSource(new MediaStream([track]));
    input.connect(analyser);
   }
 };
 const tick=(now,m)=>{
  try{
    draw.drawImage(v,0,0);
    const pixels=draw.getImageData(0,32,192,1).data;
    let id=0;
    for(let j=0;j<12;j++)if(pixels[(j*16+7)*4]>125)id+=1<<j;
    frames.push([m.presentedFrames,Math.round(m.presentationTime),Math.round(m.expectedDisplayTime),id]);
  }catch(e){errors.push(e.name);}
  v.requestVideoFrameCallback(tick);
 };
 v.requestVideoFrameCallback(tick);
 const signal=new Float32Array(analyser.fftSize);
 window.timer=setInterval(()=>{
   try{
    const t=performance.now();
    if(window.input){
     analyser.getFloatTimeDomainData(signal);
     let sq=0;
     for(const x of signal)sq+=x*x;
     energy.push([t,Math.sqrt(sq/signal.length),ac.currentTime]);
    }
   }catch(e){errors.push(e.name);}
 },8);
 window.poll=setInterval(async()=>{
  const inbound=[...(await pc.getStats()).values()].filter(r=>r.type==='inbound-rtp');
  const a=inbound.find(r=>r.kind==='audio'),b=inbound.find(r=>r.kind==='video');
  if(a&&b&&Number.isFinite(a.estimatedPlayoutTimestamp-b.estimatedPlayoutTimestamp)&&a.estimatedPlayoutTimestamp>0&&b.estimatedPlayoutTimestamp>0)stats.push([performance.now(),a.estimatedPlayoutTimestamp-b.estimatedPlayoutTimestamp]);
 },250);
 await pc.setLocalDescription(await pc.createOffer());
 return pc.localDescription.toJSON();
}
