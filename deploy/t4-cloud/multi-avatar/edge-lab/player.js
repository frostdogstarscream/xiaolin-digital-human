'use strict';
const byId=id=>document.getElementById(id);
const stage=byId('stage'),ctx=stage.getContext('2d',{alpha:false});
const frames=[], results=[], cache=new Map();
let clip, period, ac, turn=null, phase=0, anchor=performance.now(), lastTick=-1;
let drawn=0, mark=performance.now(), lastPaint=0;
const statusText=s=>byId('status').textContent=s;
const pose=p=>{const i=p%period;return Math.min(i,period-i)};
const idleAt=now=>(phase+Math.max(0,Math.floor((now-anchor)/20)))%period;
const full=()=>document.fullscreenElement?document.exitFullscreen():stage.parentElement.requestFullscreen();
byId('full').onclick=stage.ondblclick=full;
function controls(busy){
  for(const id of ['online','replay','question'])byId(id).disabled=busy;
  byId('stop').disabled=!busy;
}
function finish(t,reason){
  if(turn!==t)return;
  turn=null;
  clearTimeout(t.deadline);
  t.socket?.close();
  if(t.decoder && t.decoder.state!=='closed')t.decoder.close();
  for(const f of t.data){f.image?.close();try{f.source?.stop()}catch{}}
  if(t.last>=0){phase=(t.phase+t.last)%period;anchor=performance.now()}
  const gaps=t.gaps.sort((a,b)=>a-b);
  const r={mode:t.mode,q:t.q,reason,received:t.data.length,drawn:t.drawn,skipped:t.skipped,
    maxCanvasGap:t.maxCanvasGap,firstPacket:t.first,firstPaint:t.paint,stalls:t.stalls,bytes:t.bytes,
    kbps:t.data.length?+(t.bytes*.4/t.data.length).toFixed(1):0,
    p99:gaps[Math.max(0,Math.ceil(gaps.length*.99)-1)],max:gaps.at(-1),
    duration:t.paint?Math.round(performance.now()-t.at-t.paint):0};
  results.push(r);
  byId('rate').textContent=r.kbps? r.kbps+' kbps · '+(r.bytes/1e6).toFixed(2)+' MB':'—';
  byId('seq').textContent='—';
  statusText(reason+' · 本地待机');
  controls(false);
  lastTick=-1;
}
byId('stop').onclick=()=>finish(turn,'已停止');
function setup(t,head){
  if(head.version!==clip.version||head.side!==208)throw Error('素材版本不匹配');
  t.decoder=new VideoDecoder({
    output:img=>{
      const f=t.data[img.timestamp/20000];
      if(turn!==t||!f||img.displayWidth!==208||img.displayHeight!==208){
        img.close();finish(t,'帧格式异常');return;
      }
      f.image=img;
      while(t.data[t.ready]?.image)t.ready++;
    },error:()=>finish(t,'口型解码失败')
  });
  t.decoder.configure({codec:'avc1.42C00D',optimizeForLatency:true,hardwareAcceleration:'prefer-software'});
}
function feed(t,bytes){
  const d=new DataView(bytes.buffer,bytes.byteOffset,bytes.length);
  const n=d.getUint32(0,true), i=d.getUint16(4,true), x=d.getUint16(6,true), y=d.getUint16(8,true);
  if(n!==t.data.length||i!==pose(t.phase+n)||n>=1500||x+208>1080||y+208>1920||bytes.length<=651)
    throw Error('素材帧号不匹配');
  t.first??=Math.round(performance.now()-t.at);
  const pcm=new Int16Array(bytes.slice(11,651).buffer);
  const audio=ac.createBuffer(1,320,16000);
  audio.copyToChannel(Float32Array.from(pcm,v=>v/32768),0);
  t.data.push({i,x,y,audio});
  t.bytes+=bytes.length;
  if(!(n%10))byId('rate').textContent=(t.bytes*.4/(n+1)).toFixed(1)+' kbps';
  t.decoder.decode(new EncodedVideoChunk({type:d.getUint8(10)?'key':'delta',timestamp:n*20000,
    duration:20000,data:bytes.subarray(651)}));
}
async function complete(t,n){
  if(n!==t.data.length||n<1)throw Error('音画包不完整');
  t.total=n;
  await t.decoder.flush();
  if(turn===t&&t.ready!==n)finish(t,'缺少口型帧');
}
async function replay(t){
  const b=cache.get(t.q);
  if(!b)throw Error('本地样本不存在');
  const view=new DataView(b);
  if(turn!==t)return;
  let pos=0;
  function read(){
    const size=view.getUint32(pos,true);
    pos+=4;
    const v=new Uint8Array(b,pos,size);pos+=size;
    return v;
  }
  const head=JSON.parse(new TextDecoder().decode(read()));
  t.phase=head.phase;
  setup(t,head);
  while(pos<b.byteLength){
    if(turn!==t)return;
    if(t.data.length>t.last+32){await new Promise(resolve=>setTimeout(resolve,12));continue}
    feed(t,read());
  }
  await complete(t,head.frames);
}
function online(t){
  const ws=t.socket=new WebSocket('ws://127.0.0.1:18779/edge');
  ws.binaryType='arraybuffer';
  ws.onopen=()=>ws.send(JSON.stringify({version:clip.version,q:t.q}));
  ws.onclose=()=>{if(turn===t&&!t.total)finish(t,'隔离服务未连接，可本地回放')};
  ws.onmessage=async e=>{
    if(turn!==t)return;
    try{
      if(typeof e.data==='string'){
        const m=JSON.parse(e.data);
        if(m.type==='ready'){
          setup(t,m);
          t.phase=(idleAt(performance.now())+12)%period;
          ws.send(JSON.stringify({phase:t.phase}));
        }else if(m.type==='end')await complete(t,m.frames);
        else throw Error('未知事件');
      }else feed(t,new Uint8Array(e.data));
    }catch(err){finish(t,err.message)}
  };
}
async function start(mode){
  if(turn)return;
  controls(true);
  const t=turn={mode,q:Number(byId('question').value),at:performance.now(),last:-1,data:[],
    ready:0,scheduled:0,drawn:0,skipped:0,bytes:0,gaps:[],stalls:0};
  t.deadline=setTimeout(()=>finish(t,'请求超时'),46000);
  byId('rate').textContent='—';
  statusText(mode==='online'?'正在连接隔离口型服务…':'读取本地口型和语音…');
  try{
    ac??=new AudioContext({latencyHint:'interactive'});
    await ac.resume();
    if(turn!==t)return;
    if(mode==='online')online(t);else await replay(t);
  }catch(e){finish(t,e.message)}
}
byId('online').onclick=()=>{
  if(!window.offlineClip)return start('online');
  const q=byId('question');
  q.selectedIndex=(q.selectedIndex+1)%q.options.length;
  start('replay');
};
byId('replay').onclick=()=>start('replay');

// Give every audio block and its patch one shared sample timestamp.
// Only schedule audio that already has a decoded, matching image.
function pump(){
  const t=turn;
  if(!t||!ac||t.scheduled===t.total)return;
  if(t.next!==undefined && ac.currentTime-t.next>1 && t.ready===t.scheduled){
    finish(t,'隔离服务未连接，可本地回放');
    return;
  }
  let when=t.next;
  if(when===undefined||when<ac.currentTime){
    if(t.ready-t.scheduled<12 && (!t.total||t.ready!==t.total))return;
    if(when!==undefined)t.stalls++;
    when=ac.currentTime+.045;
  }
  while(t.scheduled<t.ready&&when<ac.currentTime+.22){
    const f=t.data[t.scheduled++];
    const node=f.source=ac.createBufferSource();
    node.buffer=f.audio;node.connect(ac.destination);
    f.when=when;
    node.start(when);
    t.next=when+=.02;
  }
}
setInterval(pump,5);
function paint(now){
  requestAnimationFrame(paint);
  const t=turn;
  let i=idleAt(now),f=null;
  if(t?.scheduled){
    const clock=ac.getOutputTimestamp().contextTime;
    let n=t.last;
    while(n+1<t.scheduled&&t.data[n+1].when<=clock)n++;
    if(n>=0){
      if(t.total===n+1&&clock>=t.next){finish(t,'播放完成');return}
      if(n===t.last){
        if(clock-t.data[n].when<.055)return;
        // No further audio is playable. Continue the silent local pose loop.
        i=(t.phase+n+Math.floor((clock-t.data[n].when)*50))%period;
      }else{
        if(t.last>=0)t.gaps.push(Math.round(now-t.prevPatch));
        else{t.paint=Math.round(performance.now()-t.at);statusText(t.mode==='online'?'云端口型 · 本机合成':'离线口型 · 本机合成')}
        for(let k=Math.max(0,t.last);k<n;k++){t.data[k].image?.close();t.data[k].image=null}
        t.skipped+=n-t.last-1;
        t.last=n;t.drawn++;t.prevPatch=now;
        f=t.data[n];i=f.i;
        if(!(n%5))byId('seq').textContent=(n+1)+' / '+(t.total||t.data.length);
      }
    }
  }
  if(!f&&lastTick===i)return;
  lastTick=i;
  ctx.drawImage(frames[pose(i)],0,0);
  if(f)ctx.drawImage(f.image,f.x,f.y);
  if(t&&t.last>=0)t.maxCanvasGap=Math.max(t.maxCanvasGap||0,Math.round(now-lastPaint));
  lastPaint=now;drawn++;
  if(now-mark>=1000){
    byId('fps').textContent=(drawn*1000/(now-mark)).toFixed(1)+' FPS';
    mark=now;drawn=0;
  }
}
async function init(){
  clip=window.offlineClip || await (await fetch('clip.json')).json();
  period=clip.count*2-2;
  for(let i=0;i<clip.count;i+=5){
    await Promise.all(Array.from({length:Math.min(5,clip.count-i)},async(_,j)=>{
      const file=clip.version+'/'+(i+j)+'.png';
      let image;
      if(window.offlineClip){
        image=new Image();
        image.src=file;
        await image.decode();
        // Retain decoded pixels rather than letting Chrome evict the PNG cache.
        image=await createImageBitmap(image);
      }else{
        const response=await fetch(file);
        image=await createImageBitmap(await response.blob());
      }
      if(image.width!==1080||image.height!==1920)throw Error('素材尺寸异常');
      frames[i+j]=image;
    }));
    byId('assets').textContent=frames.length+' / '+clip.count;
    if(i===0)ctx.drawImage(frames[0],0,0);
  }
  await Promise.all([0,1,12,21].map(async q=>{
    if(window.offlineClip){
      const bin=window.savedTurns[q];
      if(bin)cache.set(q,Uint8Array.from(atob(bin),v=>v.charCodeAt(0)).buffer);
      return;
    }
    const res=await fetch('turn'+q+'.bin');
    if(res.ok)cache.set(q,await res.arrayBuffer());
  }));
  byId('assets').textContent='1080 × 1920 · '+clip.count+' 帧';
  anchor=mark=performance.now();
  requestAnimationFrame(paint);
  statusText('本地待机 · 就绪');
  controls(false);
}
window.edgeLab={results,ready:()=>frames.length===clip?.count,idle:()=>!turn,phase:()=>lastTick};
init().catch(e=>statusText('加载失败 · '+e.message));

