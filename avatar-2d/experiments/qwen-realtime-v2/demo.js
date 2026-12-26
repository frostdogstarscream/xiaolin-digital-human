// Browser policy can deny even reading window.localStorage. Keep control,
// capture and teardown usable when preferences cannot be persisted.
function readPreference(key, denied=null){
  try{return window.localStorage.getItem(key);}
  catch{return denied;}
}
function savePreference(key, value){
  try{window.localStorage.setItem(key,value);}
  catch{/* The live page holds its own state. */}
}
const $=selector=>document.querySelector(selector);
const demo=window.qwenDemo={
  pc:null,ws:null,session:null,ready:false,provider:false,listening:false,wakeState:'off',
  events:[],mic:null,wantMic:readPreference('xiaolin_auto_mic','0')!=='0',
  rows:new Map(),voiceRows:[],voiceCounter:0,
  subtitleMode:readPreference('xiaolin_subtitle_mode')||'auto',
  subtitleFadeTimer:null,userSubFadeTimer:null,errorTimer:null,
  soundUnlocked:false,speaking:false,coordinating:false,thinking:false,userSpeaking:false,
  micDb:-100,lastActivityAt:Date.now(),
  lastPlaybackEndedAt:0,bargeHitUntil:0,postPlayTimer:null,
  avatarId:document.documentElement.dataset.presenter||'xiaolin',avatarsCatalog:[],activeAvatarInfo:null,activeView:'chat',logFilter:'all',unreadErrors:0
};
demo.takeoverPending=false;
const stage=document.querySelector('.stage');
let stageScroll=0,fsIdleTimer=null,adminHideTimer=null;
let fsFitMode=readPreference('xiaolin_fs_fit')||(window.innerWidth/Math.max(1,window.innerHeight)<=10/16?'cover':'contain');
const hasConsoleParam=new URLSearchParams(location.search).get('console')==='1';

// Keep both capture timestamps and monotonic delivery timestamps. The remote
// meter observes decoded audio, not the sound leaving the speakers.
if(window.AvatarPerformance&&$('#media-quality')){
  window.AvatarPerformance.watch(demo,$('#avatar'),$('#media-quality'),()=>reconnectMedia('画面持续停滞'),conversationOwner);
}
const capture=new window.AvatarCaptureSession();
const latency=demo.latency=new window.AvatarCaptureSession.TurnLatency((row,stats)=>{
  const label={voice:'对话',welcome:'唤醒',wake_question:'唤醒提问'}[row.source];
  if(row.seed&&demo.mic?.intervals?.length){
    const samples=demo.mic.intervals.slice().sort((a,b)=>a-b);
    row.mic_interval_p95_ms=Math.round(samples[Math.ceil(samples.length*.95)-1]);
    row.mic_interval_max_ms=Math.round(samples[samples.length-1]);
    row.mic_packet_ms=demo.packetMs;
  }
  if(demo.ws?.readyState===WebSocket.OPEN)send({type:'client_latency',response_id:row.response_id,
    tail_to_reply_ms:row.voice_to_remote_ms,audio_clock_ms:row.audio_clock_ms,
    mic_packet_ms:row.mic_packet_ms,mic_interval_p95_ms:row.mic_interval_p95_ms,mic_interval_max_ms:row.mic_interval_max_ms,
    tail_to_stop_ms:row.tail_to_stop_ms,play_notice_to_sound_ms:row.play_notice_to_sound_ms});
  const segments=[label+(row.tool_used?'工具回答':'')+'首声估算 '+row.voice_to_remote_ms+' ms'];
  if(row.stop_to_pcm_ms!=null)segments.push((row.model==='doubao-seeduplex-3.0'?'转写完成到首包 ':'断句后到首包 ')+row.stop_to_pcm_ms+' ms');
  segments.push('首包到服务端播放 '+row.pcm_to_play_ms+' ms');
  if(stats.n>=2)segments.push(stats.n+' 轮中位数 '+stats.median+' ms');
  if(stats.n>=20)segments.push('P95 '+stats.p95+' ms');
  $('#metrics').textContent=segments.join(' · ');
});
function attachReplyMeter(mic){
  capture.attachReplyMeter(mic,$('#avatar'),latency);
}

function touchActivity(){demo.lastActivityAt=Date.now();}

/* ================= ADMIN REVEAL & FULLSCREEN ================= */
function revealAdmin(sticky=false){
  stage.classList.add('admin-revealed');
  clearTimeout(adminHideTimer);
  if(sticky||hasConsoleParam||!$('#workbench-drawer').classList.contains('hidden'))return;
  adminHideTimer=setTimeout(()=>{
    if($('#workbench-drawer').classList.contains('hidden')&&!hasConsoleParam){
      stage.classList.remove('admin-revealed');
    }
  },3500);
}
if(hasConsoleParam)revealAdmin(true);

function isFullscreenActive(){
  return document.fullscreenElement===stage||stage.classList.contains('stage-expanded');
}
function applyFsFit(){
  stage.classList.toggle('fs-cover',fsFitMode==='cover');
  stage.classList.toggle('fs-contain',fsFitMode==='contain');
  const fitBtn=$('#fs-fit-btn');
  if(fitBtn){
    fitBtn.textContent=fsFitMode==='cover'?'📐 铺满全屏':'📐 完整全身';
    fitBtn.classList.toggle('hidden',!isFullscreenActive());
  }
}
function resetFsIdle(){
  stage.classList.remove('fs-idle');
  clearTimeout(fsIdleTimer);
  if(!isFullscreenActive())return;
  fsIdleTimer=setTimeout(()=>{
    if(isFullscreenActive()&&document.activeElement!==$('#text'))stage.classList.add('fs-idle');
  },3500);
}
function updateFullscreen(){
  const active=isFullscreenActive();
  if($('#fullscreen')){
    $('#fullscreen').textContent=active?'✕ 退出':'⛶ 全屏';
    $('#fullscreen').setAttribute('aria-pressed',String(active));
  }
  applyFsFit();
  if(active)resetFsIdle();
  else{clearTimeout(fsIdleTimer);stage.classList.remove('fs-idle');}
}
function exitStageFallback(){
  if(!stage.classList.contains('stage-expanded'))return;
  stage.classList.remove('stage-expanded');document.body.classList.remove('stage-fullscreen');window.scrollTo(0,stageScroll);updateFullscreen();
}
async function ensureNotNativeFullscreen(){
  if(document.fullscreenElement===stage){try{await document.exitFullscreen();}catch{}}
  updateFullscreen();
}
async function toggleFullscreen(){
  try{
    if(document.fullscreenElement===stage)await document.exitFullscreen();
    else if(stage.classList.contains('stage-expanded'))exitStageFallback();
    else{
      try{if(!stage.requestFullscreen||!document.fullscreenEnabled)throw Error('Fullscreen unavailable');await stage.requestFullscreen();}
      catch{stageScroll=window.scrollY;stage.classList.add('stage-expanded');document.body.classList.add('stage-fullscreen');}
    }
    updateFullscreen();
  }catch(reason){error('全屏切换失败：'+reason.message);}
}
if($('#fullscreen'))$('#fullscreen').onclick=toggleFullscreen;
if($('#fs-fit-btn'))$('#fs-fit-btn').onclick=()=>{
  fsFitMode=fsFitMode==='cover'?'contain':'cover';
  savePreference('xiaolin_fs_fit',fsFitMode);
  applyFsFit();resetFsIdle();
};
['mousemove','mousedown','touchstart'].forEach(evt=>stage.addEventListener(evt,e=>{
  resetFsIdle();
  if(evt==='mousemove'&&e.pointerType!=='touch'){
    const rect=stage.getBoundingClientRect();
    const nearTop=e.clientY<=rect.top+96;
    const nearRight=e.clientX>=rect.right-260&&e.clientY<=rect.top+140;
    if(nearTop||nearRight)revealAdmin(false);
  }
},{passive:true}));
if($('#text'))$('#text').addEventListener('blur',resetFsIdle);
updateFullscreen();
document.addEventListener('fullscreenchange',updateFullscreen);
document.addEventListener('keydown',event=>{
  if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='k'){
    event.preventDefault();
    if($('#workbench-drawer').classList.contains('hidden'))openWorkbench('chat');
    else closeWorkbench();
    return;
  }
  if(event.key==='Escape'){
    if(!$('#fay-modal').classList.contains('hidden'))closeFayModal();
    else if(!$('#workbench-drawer').classList.contains('hidden'))closeWorkbench();
    else exitStageFallback();
  }
});

let ambientTapCount=0,ambientTapTimer=null;
$('#holo-ambient')?.addEventListener('click',()=>{
  ambientTapCount++;
  clearTimeout(ambientTapTimer);
  ambientTapTimer=setTimeout(()=>{ambientTapCount=0;},650);
  if(ambientTapCount>=3){
    ambientTapCount=0;
    if($('#workbench-drawer').classList.contains('hidden'))openWorkbench('chat');
    else closeWorkbench();
  }
});

/* ================= HOLOGRAPHIC CLOCK & WEATHER ================= */
const WEEK_NAMES=['星期日','星期一','星期二','星期三','星期四','星期五','星期六'];
function updateHoloClock(){
  const now=new Date();
  const d=$('#holo-date'),c=$('#holo-clock');
  if(d)d.textContent=(now.getMonth()+1)+'月'+now.getDate()+'日 '+WEEK_NAMES[now.getDay()];
  if(c)c.textContent=String(now.getHours()).padStart(2,'0')+':'+String(now.getMinutes()).padStart(2,'0');
}
updateHoloClock();
setInterval(updateHoloClock,1000);

function weatherSvg(code){
  if(code===0)return '<svg viewBox="0 0 24 24" fill="none" stroke="#ffd86b" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="4.5" fill="rgba(255,216,107,0.3)"/><path d="M12 2v2.5M12 19.5V22M4.93 4.93l1.77 1.77M17.3 17.3l1.77 1.77M2 12h2.5M19.5 12H22M4.93 19.07l1.77-1.77M17.3 6.7l1.77-1.77"/></svg>';
  if(code>=95)return '<svg viewBox="0 0 24 24" fill="none" stroke="#a6dbff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6.5 16h11a3.5 3.5 0 0 0 .5-6.96A5 5 0 0 0 8.2 7.5 4 4 0 0 0 6.5 16Z" fill="rgba(166,219,255,0.22)"/><path d="M13 13l-2 4h3l-2 4" stroke="#ffd86b"/></svg>';
  if((code>=51&&code<=67)||(code>=80&&code<=82))return '<svg viewBox="0 0 24 24" fill="none" stroke="#8cd6ff" stroke-width="1.8" stroke-linecap="round"><path d="M6.5 15h11a3.5 3.5 0 0 0 .5-6.96A5 5 0 0 0 8.2 6.5 4 4 0 0 0 6.5 15Z" fill="rgba(140,214,255,0.22)"/><path d="M9 18l-1 3M13 18l-1 3M17 18l-1 3"/></svg>';
  if(code>=71&&code<=77)return '<svg viewBox="0 0 24 24" fill="none" stroke="#d8f3ff" stroke-width="1.8" stroke-linecap="round"><path d="M6.5 15h11a3.5 3.5 0 0 0 .5-6.96A5 5 0 0 0 8.2 6.5 4 4 0 0 0 6.5 15Z" fill="rgba(216,243,255,0.22)"/><circle cx="9" cy="19" r="1"/><circle cx="13" cy="20" r="1"/><circle cx="17" cy="19" r="1"/></svg>';
  return '<svg viewBox="0 0 24 24" fill="none" stroke="#e4f2ff" stroke-width="1.8" stroke-linecap="round"><path d="M6.5 17h11a3.5 3.5 0 0 0 .5-6.96A5 5 0 0 0 8.2 8.5 4 4 0 0 0 6.5 17Z" fill="rgba(228,242,255,0.22)"/></svg>';
}
async function refreshWeather(){
  try{
    const r=await fetch('/api/weather');
    if(!r.ok)return;
    const data=await r.json();
    const box=$('#holo-weather-box');
    if(!data.ok||data.temp_c===undefined){box?.classList.add('hidden');return;}
    if($('#holo-temp'))$('#holo-temp').textContent=data.temp_c+'°C';
    if($('#holo-cond'))$('#holo-cond').textContent=(data.city?data.city+' ':'')+(data.label||'');
    if($('#holo-weather-icon'))$('#holo-weather-icon').innerHTML=weatherSvg(Number(data.code||0));
    box?.classList.remove('hidden');
  }catch{}
}
refreshWeather();
setInterval(refreshWeather,30*60*1000);

/* ================= HOLOGRAPHIC WAVE SPECTRUM & GUIDE ================= */
const WAVE_COUNT=17;
const waveEl=$('#holo-wave');
const waveBars=[];
if(waveEl){
  waveEl.replaceChildren();
  for(let i=0;i<WAVE_COUNT;i++){
    const bar=document.createElement('span');
    bar.className='holo-wave-bar';
    waveEl.append(bar);
    waveBars.push(bar);
  }
}
function isPreSleepWindow(){
  const limit=Number(demo.settings?.idle_timeout_seconds??30);
  if(limit<=0||demo.wakeState!=='awake'||demo.speaking||demo.coordinating||demo.userSpeaking)return false;
  const elapsed=(Date.now()-demo.lastActivityAt)/1000;
  return elapsed>=Math.max(10,limit-5)&&elapsed<limit+2;
}
function animateHoloWave(now){
  const listenDb=Number(demo.settings?.listen_db_threshold??-40);
  const preSleep=isPreSleepWindow();
  waveEl?.classList.toggle('pre-sleep',preSleep);
  $('#mic')?.classList.toggle('pre-sleep',preSleep);
  if(waveBars.length){
    const mid=(WAVE_COUNT-1)/2;
    const micEnergy=(demo.mic&&demo.listening&&demo.micDb>listenDb)?Math.max(0.15,Math.min(1,(demo.micDb-listenDb)/28)):0;
    for(let i=0;i<WAVE_COUNT;i++){
      const dist=Math.abs(i-mid)/mid;
      const env=Math.max(0.22,1-dist*dist*0.78);
      let h=4;
      if(demo.speaking){
        const w1=Math.abs(Math.sin(now*0.0085+i*0.65));
        const w2=Math.abs(Math.cos(now*0.0052-i*0.42));
        h=5+(w1*0.65+w2*0.35)*34*env;
      }else if(micEnergy>0){
        const j=0.72+0.28*Math.sin(now*0.015+i*0.9);
        h=5+micEnergy*36*env*j;
      }else if(demo.coordinating||demo.thinking||demo.wakeState==='checking'){
        const p=(Math.sin(now*0.006-i*0.55)+1)*0.5;
        h=4+p*14*env;
      }else if(preSleep){
        const blink=(Math.sin(now*0.005)+1)*0.5;
        h=4+blink*8*env;
      }else if(demo.wakeState==='awake'){
        const breath=(Math.sin(now*0.003+i*0.4)+1)*0.5;
        h=4+breath*7*env;
      }else{
        h=3.5+(Math.sin(now*0.002+i*0.4)+1)*1.8*env;
      }
      waveBars[i].style.height=h.toFixed(1)+'px';
    }
  }
  updateHoloPromptText(preSleep);
  requestAnimationFrame(animateHoloWave);
}

const GESTURE_LABELS={'welcome-wave':'迎宾挥手','goodbye-wave':'告别挥手','acknowledge-nod':'点头确认','explain-open-palms':'伸手讲解','explain-emphasize':'单手侧伸引导',idle:'自然待机'};
function bindWakePresetButtons(){
  for(const btn of document.querySelectorAll('[data-wake-preset]')){
    btn.onclick=()=>{
      if($('#wake-word-input'))$('#wake-word-input').value=btn.dataset.wakePreset;
      for(const b of document.querySelectorAll('[data-wake-preset]'))b.classList.toggle('active',b===btn);
      if($('#wake-word-badge'))$('#wake-word-badge').textContent=primaryWakeWord(btn.dataset.wakePreset);
    };
  }
}
function applyAvatarState(avatarId,avatarsCatalog,voice,firstEvent=null){
  if(Array.isArray(avatarsCatalog)&&avatarsCatalog.length)demo.avatarsCatalog=avatarsCatalog;
  const aid=avatarId||demo.avatarId||'xiaolin';
  const prevAid=demo.avatarId;
  if(aid!==prevAid)clearConversation(firstEvent);
  demo.avatarId=aid;
  if(aid!==prevAid)demo.peerDeadline?.changeOwner?.();
  const info=(demo.avatarsCatalog||[]).find(a=>a.id===aid)||null;
  demo.activeAvatarInfo=info;
  const name=info?.name||(aid==='peizong'?'范晓晴':'小霖');
  document.title=name+' · 全息数字人展台';
  if($('#persona-name'))$('#persona-name').textContent=name;
  if($('#barge-persona-label'))$('#barge-persona-label').textContent=name;
  if($('#barge-persona-label2'))$('#barge-persona-label2').textContent=name;
  const allowed=new Set(demo.avatarsCatalog.map(a=>a.id));
  const picker=$('#avatar-choice');
  if(picker){
    for(const option of picker.options)option.disabled=option.hidden=allowed.size>0&&!allowed.has(option.value);
    picker.value=aid;
    picker.disabled=allowed.size===1;
  }
  for(const btn of document.querySelectorAll('[data-avatar-switch]')){
    btn.style.display=allowed.size===1||allowed.size>0&&!allowed.has(btn.dataset.avatarSwitch)?'none':'';
    btn.classList.toggle('active',btn.dataset.avatarSwitch===aid);
  }
  if($('#current-voice-avatar')){
    $('#current-voice-avatar').textContent=info?.voice_label||(voice?`${voice} · 50fps DiT-v2`:'longanqian_v3.1 · 50fps DiT-v2');
  }
  const presetsRow=$('#wake-presets-row');
  if(presetsRow&&(prevAid!==aid||info?.wake_presets?.length)){
    presetsRow.replaceChildren();
    for(const preset of info?.wake_presets||[]){
      const b=document.createElement('button');
      b.type='button';b.className='preset-btn';b.dataset.wakePreset=preset;
      b.textContent=primaryWakeWord(preset);
      presetsRow.append(b);
    }
    bindWakePresetButtons();
  }
  const musetalkOpt=$('#lipsync-choice option[value="musetalk"]');
  if(musetalkOpt)musetalkOpt.disabled=(aid==='peizong');
  if(aid==='peizong'&&$('#lipsync-choice'))$('#lipsync-choice').value='wav2lip';
  const supportsFay=info?(info.supports_fay_admin!==false):(aid==='xiaolin');
  $('#fay-persona-btn')?.classList.toggle('hidden',!supportsFay);
  $('#open-fay-from-settings')?.classList.toggle('hidden',!supportsFay);
  if(aid==='peizong')taskWrap?.classList.add('hidden');
  if(prevAid!==aid&&$('#poster-fallback')&&!$('#poster-fallback').classList.contains('hidden-frame')){
    $('#poster-fallback').src='/api/poster?avatar='+encodeURIComponent(aid)+'&t='+Date.now();
  }
  renderHoloSamples();
  updateControls();
  if((aid!==prevAid||firstEvent?.type==='ready')&&
     !$('#workbench-drawer')?.classList.contains('hidden')&&
     (demo.activeView==='knowledge'||demo.activeView==='logs')){
    switchView(demo.activeView);
  }
}
async function switchAvatar(targetId){
  if(!targetId||targetId===demo.avatarId)return;
  const active=conversationOwner(false);
  const btns=[...document.querySelectorAll('[data-avatar-switch]')];
  btns.forEach(b=>{b.disabled=true;});
  if($('#avatar-choice'))$('#avatar-choice').disabled=true;
  const prevState=$('#state')?.textContent||'';
  state('切换数字人…');
  try{
    const res=await api('/api/avatar',{method:'POST',body:JSON.stringify({avatar_id:targetId})});
    if(!active())return;
    applyAvatarState(res.avatar_id,res.avatars,res.voice);
    applySettings(res.settings);
    applyFaySummary(res.fay);
    const info=demo.activeAvatarInfo;
    const pname=info?.name||(targetId==='peizong'?'范晓晴':'小霖');
    state('已切换 · '+pname);
    $('#metrics').textContent='已零断流切换至：'+pname;
  }catch(reason){
    if(!active())return;
    error('数字人切换失败：'+reason.message);
    if(prevState)state(prevState);
  }finally{
    if(active()){
      btns.forEach(b=>{b.disabled=false;});
      if($('#avatar-choice'))$('#avatar-choice').disabled=demo.avatarsCatalog.length===1;
    }
  }
}
for(const btn of document.querySelectorAll('[data-avatar-switch]')){
  btn.onclick=()=>switchAvatar(btn.dataset.avatarSwitch);
}
$('#avatar-choice')?.addEventListener('change',e=>switchAvatar(e.target.value));

function primaryWakeWord(raw){
  const parts=String(raw||'').split(/[,，/、;；|\n]+/).map(s=>s.trim()).filter(Boolean);
  return parts[0]||(demo.avatarId==='peizong'?'你好范总':'小霖小霖');
}
function currentWakeWord(){
  return primaryWakeWord(demo.settings?.wake_word);
}
function syncWakeWordUI(raw,forceInput=false){
  const spec=String(raw||demo.settings?.wake_word||'').trim()||primaryWakeWord();
  const word=primaryWakeWord(spec);
  if($('#holo-wake-word'))$('#holo-wake-word').textContent=word;
  if($('#wake-word-badge'))$('#wake-word-badge').textContent=word;
  if($('#wake-word-choice-label'))$('#wake-word-choice-label').textContent=word;
  const input=$('#wake-word-input');
  if(input&&(forceInput||document.activeElement!==input))input.value=spec;
  for(const btn of document.querySelectorAll('[data-wake-preset]')){
    btn.classList.toggle('active',btn.dataset.wakePreset===spec);
  }
  if(demo.wakeState==='waiting'){
    if($('#wake-state'))$('#wake-state').textContent='等待唤醒：'+word;
    state('待唤醒·'+word);
  }else if(demo.wakeState==='off'){
    if($('#wake-state'))$('#wake-state').textContent='唤醒词：'+word;
  }
  updateControls();
}
function isAvatarSpeakingWindow(){
  if(demo.speaking)return true;
  return demo.lastPlaybackEndedAt>0&&(performance.now()-demo.lastPlaybackEndedAt)<450;
}
function refreshMicMeterUI(){
  const fill=$('#mic-db-fill');
  const track=$('#mic-db-track');
  const badge=$('#mic-db-val');
  const orb=$('#mic');
  const listenDb=Number($('#listen-db-range')?.value??demo.settings?.listen_db_threshold??-40);
  const bargeDb=Number($('#barge-db-range')?.value??demo.settings?.barge_in_db_threshold??-24);
  if(!demo.mic){
    demo.bargeHitUntil=0;
    if(fill){fill.style.width='0%';fill.classList.remove('speaking-over-threshold','below-listen');}
    track?.classList.remove('speaking-over-threshold');
    if(badge){badge.textContent='未开启麦克风';badge.classList.remove('speaking-over-threshold','below-listen');}
    orb?.classList.remove('barge-over');
    waveEl?.classList.remove('barge-over');
    return;
  }
  const db=Number(demo.micDb??-100);
  const pct=Math.max(0,Math.min(100,((db+65)/65)*100));
  const speakingWin=isAvatarSpeakingWindow();
  const now=performance.now();
  if(speakingWin&&db>=bargeDb)demo.bargeHitUntil=now+260;
  else if(!speakingWin)demo.bargeHitUntil=0;
  const overBarge=speakingWin&&(db>=bargeDb||now<demo.bargeHitUntil);
  const belowListen=!speakingWin&&db<listenDb;
  if(fill){
    fill.style.width=pct.toFixed(1)+'%';
    fill.classList.toggle('speaking-over-threshold',overBarge);
    fill.classList.toggle('below-listen',!overBarge&&belowListen);
  }
  track?.classList.toggle('speaking-over-threshold',overBarge);
  orb?.classList.toggle('barge-over',overBarge);
  waveEl?.classList.toggle('barge-over',overBarge);
  if(badge){
    const dbText=db.toFixed(1)+' dBFS';
    badge.textContent=overBarge?(dbText+' · 已超打断阈值'):(speakingWin?(dbText+' · 播报防串音'):(belowListen?(dbText+' · 底噪过滤'):(dbText+' · 正常收音')));
    badge.classList.toggle('speaking-over-threshold',overBarge);
    badge.classList.toggle('below-listen',!overBarge&&belowListen);
  }
}

let lastPromptText='';
function updateHoloPromptText(preSleep){
  const el=$('#holo-prompt-state');
  if(!el)return;
  let txt='准备连接中…';
  if(!demo.ready)txt=demo.connectionHint||'连接中…';
  else if(demo.coordinating||demo.thinking)txt='正在为您查询…';
  else if(demo.speaking)txt='正在为您解答';
  else if(demo.userSpeaking)txt='正在聆听…';
  else if(preSleep)txt='即将回到待机…';
  else if(demo.wakeState==='checking')txt='正在识别唤醒词…';
  else if(demo.wakeState==='awake')txt='请说出您的问题';
  else if(demo.mic&&demo.listening)txt='说“'+currentWakeWord()+'”唤醒';
  else if(demo.soundUnlocked)txt='点击麦克风开启语音';
  else txt='轻触屏幕开启语音';
  if(txt!==lastPromptText){el.textContent=txt;lastPromptText=txt;}
}
requestAnimationFrame(animateHoloWave);

const SAMPLE_SETS={
  '部门接待':['介绍一下数智化支撑中心','你们主要承担哪些技术职责？','有哪些代表性的落地项目？'],
  '项目讲解':['介绍一下徐州12345政务项目','中心医院项目技术路线是什么？','智慧景区或光伏案例是怎么做的？'],
  '通用问答':['数智化支撑中心定位是什么？','你们和政企客户部怎么协同？','12345政务项目取得了什么成果？'],
  '__default':['你好小霖，简单介绍一下你自己','你能帮参观来宾做些什么？','说说你的语音打断和连续对话能力']
};
function renderHoloSamples(){
  const box=$('#holo-samples');
  if(!box)return;
  const info=demo.activeAvatarInfo;
  const aid=demo.avatarId||'xiaolin';
  const presets=aid==='xiaolin'?demo.fay?.profile_presets:null;
  const task=presets?.['任务'];
  const badge=$('#holo-role-badge');
  if(badge){
    badge.textContent=aid==='peizong'?(info?.role_badge||'范晓晴 · 劳模创新示例馆'):(presets?'徐州移动 · 数智化支撑中心':((demo.fay?.persona_name||info?.name||'小霖')+' · 全息语音交互'));
  }
  if(aid==='peizong'){
    // The dedicated display already has the complete guide, even before JS.
    if(box.dataset.presenterSamples!=='peizong'){
      const samples=$('#peizong-guide')?.content.querySelector('#holo-samples');
      if(samples)box.replaceChildren(...samples.cloneNode(true).childNodes);
    }
    return;
  }
  const items=presets?(Array.isArray(SAMPLE_SETS[task])?SAMPLE_SETS[task]:SAMPLE_SETS['部门接待']):SAMPLE_SETS['__default'];
  box.replaceChildren();
  for(const q of items){
    const btn=document.createElement('button');
    btn.type='button';
    btn.className='holo-sample-chip';
    btn.textContent='“'+q+'”';
    btn.onclick=()=>askViaStage(q);
    box.append(btn);
  }
}
renderHoloSamples();

function syncHoloGuide(){
  const guide=$('#holo-guide');
  const layer=$('#subtitle-layer');
  if(guide)guide.classList.remove('hidden-guide');
  if(layer)layer.classList.toggle('hidden',demo.subtitleMode==='off');
}

/* ================= AUDIO-CLOCK SYNCHRONIZED FLOATING SUBTITLES ================= */
const CAPTION_LAG_MS=220;
const CAPTION_ANCHOR_MS=400;
const captionSegmenter=window.Intl?.Segmenter?new Intl.Segmenter('zh',{granularity:'word'}):null;
let captionTrack=null;

function cleanCaption(text){
  return String(text||'')
    .replace(/<think\b[^>]*>[\s\S]*?(?:<\/think>|$)/gi,'')
    .replace(/<tool_call\b[^>]*>[\s\S]*?(?:<\/tool_call>|$)/gi,'')
    .replace(/<\/?prestart\b[^>]*>/gi,'')
    .replace(/\[\s*(?:gesture|action|motion|emotion|tool|tool_call|function|call)\s*:[^\]]*\]/gi,'')
    .trim();
}
function captionWeight(word){
  if(/^[。！？.!?；;]+$/u.test(word))return 5;
  if(/^[，、,:：]+$/u.test(word))return 2.5;
  if(/^\s+$/u.test(word))return 0;
  if(/^[a-z0-9][a-z0-9.%'-]*$/iu.test(word))return Math.max(1.5,word.length*0.7);
  return Array.from(word).length;
}
function captionClauses(text,complete){
  const result=[];
  const limit=window.innerWidth<520?18:23;
  const segments=text.match(/[^。！？!?；;，、,:：\n]+[。！？!?；;，、,:：]*|[。！？!?；;，、,:：]+|\n/gu)||[];
  for(const [index,segment] of segments.entries()){
    const raw=captionSegmenter
      ?Array.from(captionSegmenter.segment(segment),item=>item.segment)
      :(segment.match(/[a-z0-9][a-z0-9.%'-]*|\s+|[^\s]/giu)||[]);
    let words=[],length=0;
    const flush=()=>{
      while(words.length&&/^\s+$/u.test(words[0].text))words.shift();
      while(words.length&&/^\s+$/u.test(words[words.length-1].text))words.pop();
      const value=words.map(w=>w.text).join('').trim();
      if(value)result.push({text:value,words,weight:words.reduce((sum,w)=>sum+w.weight,0)});
      words=[];length=0;
    };
    for(const word of raw){
      const size=Array.from(word).length;
      if(words.length&&length+size>limit&&!/^[。！？.!?；;，、,:：\s]+$/u.test(word))flush();
      words.push({text:word,weight:captionWeight(word)});
      length+=size;
    }
    if(complete||index<segments.length-1||/[。！？.!?；;，、,:：\n]$/u.test(segment))flush();
  }
  return result;
}
function beginCaption(id){
  stopCaption(true);
  clearTimeout(demo.subtitleFadeTimer);
  captionTrack={id,transcript:'',cues:[],timeline:[],dirty:true,complete:false,duration:0,
    queued:Infinity,anchor:0,at:0,shown:null,playing:false,ended:false,frame:0,index:-1,shownTime:0};
  showAssistantSubtitle(null);
}
function setCaptionText(id,text){
  const track=captionTrack;
  if(!track||track.id!==id||track.ended)return;
  track.transcript=cleanCaption(text);
  track.dirty=true;
}
function addCaptionCue(event){
  const track=captionTrack;
  const text=cleanCaption(event.text);
  if(!track||track.id!==event.response_id||track.ended||!text||event.duration<=0)return;
  track.cues.push({start:event.start*1000,duration:event.duration*1000,text});
  track.dirty=true;
}
function captionTimeline(track){
  if(!track.dirty)return track.timeline;
  const blocks=track.cues.length
    ?track.cues.map(cue=>({...cue,clauses:captionClauses(cue.text,true)}))
    :[{start:0,duration:track.duration,clauses:captionClauses(track.transcript,track.complete)}];
  const rate=5.8*(Number(demo.fay?.speech_rate)||1);
  const timeline=[];
  for(const block of blocks){
    const weight=block.clauses.reduce((sum,clause)=>sum+clause.weight,0);
    const msPerWeight=block.duration>0?block.duration/Math.max(1,weight):1000/rate;
    let at=block.start;
    for(const clause of block.clauses){
      const duration=clause.weight*msPerWeight;
      timeline.push({...clause,start:at,end:at+duration});
      at+=duration;
    }
  }
  track.dirty=false;
  track.timeline=timeline;
  return timeline;
}
function renderCaption(track,position,{final=false,interrupt=false}={}){
  const timeline=captionTimeline(track);
  if(!timeline.length||position<0){
    if(interrupt){track.shown=null;showAssistantSubtitle(null);}
    return;
  }
  let index=timeline.findLastIndex(clause=>clause.start<=position);
  if(final)index=timeline.length-1;
  if(!interrupt)index=Math.max(index,Math.min(track.index,timeline.length-1));
  if(index<0){
    if(interrupt){track.shown=null;showAssistantSubtitle(null);}
    return;
  }
  track.index=index;
  const clause=timeline[index];
  let spoken=clause.text,upcoming='';
  if(!final){
    if(position<clause.end&&clause.words?.length){
      const ratio=Math.max(0,Math.min(1,(position-clause.start)/Math.max(1,clause.end-clause.start)));
      const targetWeight=ratio*clause.weight;
      let used=0,cut=0;
      for(let i=0;i<clause.words.length;i++){
        used+=clause.words[i].weight;
        if(used<=targetWeight||(!interrupt&&i===0))cut=i+1;
      }
      spoken=clause.words.slice(0,cut).map(w=>w.text).join('');
      upcoming=interrupt?'':clause.words.slice(cut).map(w=>w.text).join('');
      if(interrupt)spoken=spoken.trimEnd();
      if(!spoken&&interrupt)spoken=clause.words[0]?.text||'';
    }else if(interrupt){
      spoken=clause.text;
      upcoming='';
    }
  }
  const shown={previous:timeline[index-1]?.text||'',spoken,upcoming};
  if(shown.previous!==track.shown?.previous||shown.spoken!==track.shown?.spoken||shown.upcoming!==track.shown?.upcoming){
    track.shown=shown;
    showAssistantSubtitle(shown,track.playing&&!final&&!interrupt);
  }
}
function captionFrame(stamp){
  const track=captionTrack;
  if(!track?.playing||track.ended)return;
  const estimate=Math.min(track.queued,track.anchor+Math.min(CAPTION_ANCHOR_MS,Math.max(0,stamp-track.at)));
  if(stamp-track.shownTime>=45){
    track.shownTime=stamp;
    renderCaption(track,estimate-CAPTION_LAG_MS);
  }
  track.frame=requestAnimationFrame(captionFrame);
}
function updateCaption(event){
  const track=captionTrack;
  if(!track||track.id!==event.response_id||track.ended)return;
  switch(event.type){
    case 'playing':
      if(track.playing)return;
      track.playing=true;track.at=performance.now();
      track.frame=requestAnimationFrame(captionFrame);
      clearTimeout(demo.userSubFadeTimer);
      demo.userSubFadeTimer=setTimeout(()=>$('#subtitle-user').classList.add('caption-user-fading'),1200);
      break;
    case 'response_done':
      if(event.audio_seconds>0)track.duration=event.audio_seconds*1000;
      track.complete=true;track.dirty=true;
      if(event.audio_seconds===0&&!track.playing&&track.transcript){renderCaption(track,Infinity,{final:true});stopCaption(false);}
      break;
    case 'subtitle_progress':
      if(!track.playing)return;
      track.anchor=Math.max(track.anchor,event.played_ms??event.seconds*1000);
      track.at=performance.now();
      if(event.total_ms>0){
        track.queued=Math.max(track.anchor,event.total_ms);
        if(event.final&&track.duration!==event.total_ms){
          track.duration=event.total_ms;
          track.dirty=true;
        }
      }
      break;
    case 'playback_done':
      track.complete=true;track.dirty=true;
      renderCaption(track,Infinity,{final:true});
      stopCaption(false);
      break;
  }
}
function stopCaption(discard=false){
  const track=captionTrack;
  if(!track||track.ended)return;
  if(discard&&track.playing){
    const estimate=Math.min(track.queued,track.anchor+Math.min(CAPTION_ANCHOR_MS,Math.max(0,performance.now()-track.at)));
    renderCaption(track,estimate-CAPTION_LAG_MS,{interrupt:true});
  }
  cancelAnimationFrame(track.frame);
  track.playing=false;track.ended=true;
  clearTimeout(demo.userSubFadeTimer);
  scheduleSubtitleFade(discard);
}
function updateSubtitleBtn(){
  const labels={auto:'💬 字幕·智能',always:'💬 字幕·常驻',off:'💬 字幕·关'};
  $('#subtitle-btn').textContent=labels[demo.subtitleMode]||'💬 字幕';
  $('#subtitle-btn').classList.toggle('active',demo.subtitleMode!=='off');
  $('#subtitle-layer').classList.toggle('hidden',demo.subtitleMode==='off');
  if(demo.subtitleMode!=='off'&&captionTrack?.shown)showAssistantSubtitle(captionTrack.shown,captionTrack.playing);
  if(demo.subtitleMode==='always'&&($('#subtitle-assistant').textContent||$('#subtitle-user').textContent)){
    clearTimeout(demo.subtitleFadeTimer);
    $('#subtitle-layer').classList.remove('faded');
  }
  syncHoloGuide();
}
$('#subtitle-btn').onclick=()=>{
  const order=['auto','always','off'];
  demo.subtitleMode=order[(order.indexOf(demo.subtitleMode)+1)%order.length];
  savePreference('xiaolin_subtitle_mode',demo.subtitleMode);
  updateSubtitleBtn();
};
function showUserSubtitle(text){
  if(demo.subtitleMode==='off')return;
  const el=$('#subtitle-user');
  const val=cleanCaption(text);
  clearTimeout(demo.userSubFadeTimer);
  el.classList.remove('caption-user-fading');
  if(!val){el.classList.add('hidden');el.textContent='';syncHoloGuide();return;}
  el.textContent=val;
  el.classList.remove('hidden');
  clearTimeout(demo.subtitleFadeTimer);
  $('#subtitle-layer').classList.remove('faded','hidden');
  syncHoloGuide();
}
let subtitleNodes=null;
function ensureSubtitleNodes(el){
  if(subtitleNodes&&subtitleNodes.root===el&&el.contains(subtitleNodes.cur))return subtitleNodes;
  el.replaceChildren();
  const prev=document.createElement('span');
  prev.className='caption-line caption-previous hidden';
  const cur=document.createElement('span');
  cur.className='caption-line caption-current hidden';
  const spoken=document.createElement('span');
  spoken.className='sub-spoken';
  const upcoming=document.createElement('span');
  upcoming.className='sub-upcoming';
  cur.append(spoken,upcoming);
  el.append(prev,cur);
  subtitleNodes={root:el,prev,cur,spoken,upcoming,clauseKey:''};
  return subtitleNodes;
}
function showAssistantSubtitle(lines,playing=false){
  if(demo.subtitleMode==='off')return;
  const el=$('#subtitle-assistant');
  const nodes=ensureSubtitleNodes(el);
  const prevText=lines?.previous||'';
  const spokenText=lines?.spoken||'';
  const upcomingText=lines?.upcoming||'';
  const hasCur=Boolean(spokenText||upcomingText);
  const hasAny=Boolean(prevText||hasCur);
  if(nodes.prev.textContent!==prevText)nodes.prev.textContent=prevText;
  nodes.prev.classList.toggle('hidden',!prevText);
  if(nodes.spoken.textContent!==spokenText)nodes.spoken.textContent=spokenText;
  if(nodes.upcoming.textContent!==upcomingText)nodes.upcoming.textContent=upcomingText;
  nodes.cur.classList.toggle('hidden',!hasCur);
  const clauseKey=hasCur?(prevText+'\u0000'+(spokenText+upcomingText)):'';
  if(clauseKey&&clauseKey!==nodes.clauseKey&&playing){
    nodes.cur.classList.remove('caption-clause-enter');
    void nodes.cur.offsetWidth;
    nodes.cur.classList.add('caption-clause-enter');
  }else if(!clauseKey){
    nodes.cur.classList.remove('caption-clause-enter');
  }
  nodes.clauseKey=clauseKey;
  el.classList.toggle('hidden',!hasAny);
  el.classList.toggle('speaking',playing&&hasAny);
  if(!hasAny){syncHoloGuide();return;}
  clearTimeout(demo.subtitleFadeTimer);
  $('#subtitle-layer').classList.remove('faded','hidden');
  syncHoloGuide();
}
function scheduleSubtitleFade(interrupted=false){
  $('#subtitle-assistant').classList.remove('speaking');
  if(!interrupted&&demo.subtitleMode!=='auto')return;
  clearTimeout(demo.subtitleFadeTimer);
  demo.subtitleFadeTimer=setTimeout(()=>{
    $('#subtitle-layer').classList.add('faded');
    setTimeout(syncHoloGuide,360);
  },interrupted?1800:4600);
}
updateSubtitleBtn();

/* ================= CONNECTION & STATE HELPERS ================= */
let reconnectTimer=null,connectDeadline=null,disconnectTimer=null,reconnectAttempts=0,leaving=false;
let handshakeTimer=null, retryQuota=false, controlOnlyRetry=false;
let relayRetry=false;
const smartRoute=AvatarTransport.routeController();
function connectionNotice(label,detail,manual=false){
  demo.connectionHint=label;
  stage.classList.remove('media-live');
  const banner=$('#connect-banner');
  banner.textContent=detail;
  banner.classList.remove('hidden');
  $('#sound-prompt')?.classList.add('hidden');
  $('#reconnect').hidden=!manual;
  $('#holo-status-text').textContent=label;
  $('#rtc').textContent=detail;
  updateHoloPromptText(false);
}
let cancelStandbyRelease=null;
// A role can change twice while video.play() is still pending. A role name,
// a reused session label, or an open socket alone cannot identify its owner.
let conversationGeneration=0;
function conversationOwner(media=true){
  const {ws,pc,session,avatarId}=demo;
  const generation=conversationGeneration;
  return ()=>!leaving&&generation===conversationGeneration&&demo.ws===ws&&(!media||demo.pc===pc)&&
    demo.session===session&&demo.avatarId===avatarId;
}
function clearConversation(firstEvent=null){
  conversationGeneration++;
  // A role can change without replacing either connection. Votes and
  // outstanding probes belong to the previous conversation in that case.
  if(demo.pathProof)demo.pathProof.interrupt();
  else if(demo.pc&&demo.checkRoute)smartRoute.attach(demo.pc,performance.now());
  clearWorkbench();
  demo.events.length=0;
  if(firstEvent)demo.events.push(firstEvent);
  demo.rows.clear();demo.voiceRows.length=0;
  demo.lastResponse=demo.lastCapability=demo.pendingResponseId=null;
  demo.lastPlaybackEndedAt=demo.bargeHitUntil=0;
  latency.reset();latency.history.length=0;
  latency.wakeDelivery?.clear();
  clearTimeout(demo.postPlayTimer);
  clearTimeout(demo.subtitleFadeTimer);clearTimeout(demo.userSubFadeTimer);
  if(captionTrack)cancelAnimationFrame(captionTrack.frame);
  captionTrack=subtitleNodes=null;
  for(const key of ['#messages','#metrics','#subtitle-user','#subtitle-assistant']){
    const el=$(key);
    if(el)el.textContent='';
  }
  $('#subtitle-user')?.classList.add('hidden');
  $('#subtitle-layer')?.classList.add('faded');
  if($('#text'))$('#text').value='';
}
function releaseMedia(released=null){
  cancelStandbyRelease?.();cancelStandbyRelease=null;
  const {ws,pc}=demo;
  demo.peerDeadline?.close();demo.peerDeadline=null;
  demo.pathProof?.close();demo.pathProof=null;
  if(demo.latency?.wakeDelivery){
    demo.latency.wakeDelivery.clear();
    demo.latency.wakeDelivery=null;
  }
  demo.ws=null;demo.pc=null;demo.session=null;demo.ready=false;demo.checkRoute=null;
  demo.provider=false;demo.wakeState='off';demo.voiceRows=[];
  demo.userSpeaking=false;demo.speaking=false;demo.thinking=false;demo.coordinating=false;
  clearConversation();
  stopMic(true);
  if(ws){
    ws.onmessage=ws.onclose=ws.onerror=null;
    if(released)cancelStandbyRelease=AvatarTransport.requestStandbyRelease(ws,released);
    else ws.close();
  }
  if(pc){pc.onconnectionstatechange=pc.ontrack=null;pc.close();}
  $('#avatar').srcObject=null;
  stage.classList.remove('media-live');
}
function reconnectMedia(reason,controlLost=false,recoveredRelay=false,planned=false){
  if(leaving||reconnectTimer)return;
  controlOnlyRetry=controlLost && !retryQuota && demo.ready && demo.pc?.connectionState==='connected';
  relayRetry=controlOnlyRetry && recoveredRelay===true;
  clearTimeout(handshakeTimer);
  clearTimeout(connectDeadline);clearTimeout(disconnectTimer);
  const confirmedRetry=planned && controlOnlyRetry && !reconnectAttempts &&
    demo.wakeState==='waiting' && !demo.provider && !document.hidden && AvatarTransport.idle(demo);
  let timer=null;
  const retry=()=>{
    if(!timer||timer!==reconnectTimer)return;
    clearTimeout(timer);reconnectTimer=null;
    cancelStandbyRelease?.();cancelStandbyRelease=null;
    if(!leaving&&!demo.ws&&!demo.pc)controlConnect();
  };
  releaseMedia(confirmedRetry?retry:null);
  $('#poster-fallback')?.classList.remove('hidden-frame');
  $('#connect-banner')?.classList.remove('hidden');
  $('#rtc-dot')?.classList.remove('connected','waiting','awake','speaking');
  if(reconnectAttempts>=3){
    connectionNotice('连接未完成',reason+'。请检查网络后重试',true);
    return;
  }
  reconnectAttempts++;$('#rtc').textContent='重连中（'+reconnectAttempts+'/3）';error('');
  const delay=retryQuota?4000*reconnectAttempts:1500*reconnectAttempts;
  connectionNotice('正在重连 '+reconnectAttempts+'/3',reason+'，稍后自动重试');
  if(confirmedRetry)timer=reconnectTimer=setTimeout(retry,delay);
  else reconnectTimer=setTimeout(()=>{reconnectTimer=null;controlConnect();},delay);
}
function state(value){$('#state').textContent=value;}
function error(value){
  clearTimeout(demo.errorTimer);
  $('#error').textContent=value||'';
  if(value)demo.errorTimer=setTimeout(()=>{if($('#error').textContent===value)$('#error').textContent='';},5500);
}
function send(value){if(demo.ws?.readyState!==WebSocket.OPEN)throw Error('控制连接尚未就绪');demo.ws.send(JSON.stringify(value));}
function row(role,text,id){
  const display=(role==='assistant')?cleanCaption(text):String(text||'');
  if(role==='assistant'){
    if(display)setCaptionText(id,display);
    if(!display&&!demo.rows.has(id))return null;
  }
  let element=id&&demo.rows.get(id);
  if(!element){
    element=document.createElement('div');
    element.className='message '+role;
    const label=document.createElement('label');
    label.textContent=role==='user'?'你':($('#persona-name').textContent||'小霖');
    element.append(label,document.createElement('span'));
    $('#messages').append(element);
    if(id)demo.rows.set(id,element);
    // A kiosk can stay open for days. Evict the row and its references together.
    const messages=$('#messages');
    while(messages.childElementCount>100){
      const oldest=messages.firstElementChild;
      for(const [key,node] of demo.rows){
        if(node!==oldest)continue;
        demo.rows.delete(key);
        demo.voiceRows=demo.voiceRows.filter(id=>id!==key);
        break;
      }
      oldest.remove();
    }
  }
  element.querySelector('span').textContent=display;
  $('#messages').scrollTop=$('#messages').scrollHeight;
  if(role==='user')showUserSubtitle(display);
  return element;
}
async function sound(forceUnmute=false){
  const current=conversationOwner();
  const video=$('#avatar');
  const shouldUnmute=forceUnmute||video.muted;
  video.muted=!shouldUnmute;
  if(shouldUnmute){
    await video.play();
    if(!current())return;
    demo.soundUnlocked=true;
    $('#sound').textContent='🔊 声音';
    $('#sound').classList.add('active');
    $('#sound-prompt').classList.add('hidden');
  }else{
    $('#sound').textContent='🔇 已静音';
    $('#sound').classList.remove('active');
  }
  updateControls();
}
function seedVoice(model=demo.settings?.model){
  return model==='doubao-seeduplex-3.0';
}
function modelLabel(model){
  return seedVoice(model)?'豆包 Seeduplex 3.0':model==='qwen-audio-3.1-realtime-plus'?'千问 Audio 3.1 Plus':'千问 Audio 3.1 Flash';
}
function modelNote(){
  const fay=$('#dialogue-mode-choice').value==='fay_agent';
  $('#model-choice').disabled=fay;
  $('#model-note').textContent=fay?'Fay 模式使用独立的对话引擎。':seedVoice($('#model-choice').value)?
    '豆包使用麦克风和自动断句，暂不支持文字提问。保存后请重新唤醒数字人。':
    '支持语音和文字提问。切换模型会结束当前对话，视频保持连接。';
}
function updateControls(){
  const connected=demo.pc?.connectionState==='connected';
  if($('#send'))$('#send').disabled=!connected||seedVoice();
  if($('#mic'))$('#mic').disabled=!connected;
  const canInterrupt=Boolean(demo.speaking||demo.coordinating||demo.thinking);
  if($('#interrupt'))$('#interrupt').disabled=!canInterrupt;
  if($('#stop'))$('#stop').disabled=!demo.provider&&!demo.mic;
  if($('#sleep'))$('#sleep').disabled=!demo.mic||demo.wakeState!=='awake';
  const micBtn=$('#mic');
  if(micBtn){
    micBtn.classList.toggle('listening',Boolean(demo.mic&&demo.listening&&demo.wakeState!=='awake'));
    micBtn.classList.toggle('awake',Boolean(demo.mic&&demo.wakeState==='awake'));
  }
  const dot=$('#rtc-dot');
  const topTxt=$('#holo-status-text');
  if(dot){
    dot.classList.toggle('connected',connected);
    dot.classList.toggle('waiting',Boolean(connected&&demo.listening&&demo.wakeState!=='awake'));
    dot.classList.toggle('awake',Boolean(demo.wakeState==='awake'));
    dot.classList.toggle('speaking',Boolean(demo.speaking));
  }
  if(topTxt){
    if(!connected)topTxt.textContent=demo.connectionHint||'连接中…';
    else if(demo.speaking||demo.wakeState==='awake')topTxt.textContent='语音对话中';
    else if(demo.listening)topTxt.textContent='待唤醒 · '+currentWakeWord();
    else topTxt.textContent='就绪 · 点击激活语音';
  }
  const tip=$('#holo-bottom-tip');
  if(tip){
    const curName=demo.activeAvatarInfo?.name||($('#persona-name')?.textContent||'小霖');
    if(!connected)tip.textContent=demo.connectionHint||curName+'正在就位…';
    else if(demo.speaking||demo.coordinating||demo.thinking||demo.wakeState==='awake')tip.textContent='说 停止回复 打断';
    else if(demo.listening)tip.textContent='说 '+currentWakeWord()+' 唤醒';
    else tip.textContent='轻触屏幕开启全息语音';
  }
  if($('#text'))$('#text').placeholder=demo.mic?('说“'+currentWakeWord()+'”，或输入调试问题…'):'输入问题直接调试…';
  syncHoloGuide();
}
$('#avatar').addEventListener('playing',()=>{if($('#avatar').videoWidth>0)$('#poster-fallback')?.classList.add('hidden-frame');});
$('#avatar').addEventListener('loadeddata',()=>{if($('#avatar').videoWidth>0)$('#poster-fallback')?.classList.add('hidden-frame');});

async function activateHoloSession(){
  const current=conversationOwner();
  try{
    if(!demo.soundUnlocked||$('#avatar').muted){
      await sound(true);
    }
    if(!current())return;
    if(demo.pc?.connectionState==='connected'&&!demo.mic){
      await startMic();
    }
    if(current())$('#sound-prompt')?.classList.add('hidden');
  }catch(reason){
    if(current())error(reason.message);
  }
}
async function tryAutoEnterHolo(){
  const current=conversationOwner();
  try{await sound(true);}catch{}
  if(!current())return;
  if(demo.wantMic&&!demo.mic&&demo.pc?.connectionState==='connected'){
    try{await startMic({autoRestore:true});}
    catch{
      // Browser requires user tap for audio/mic permissions; show clean single-tap CTA
      if(current()&&(!demo.soundUnlocked||!demo.mic))$('#sound-prompt')?.classList.remove('hidden');
    }
  }
  if(!current())return;
  if(!demo.soundUnlocked||$('#avatar').muted||(!demo.wantMic&&!demo.mic)){
    $('#sound-prompt')?.classList.remove('hidden');
  }
}

async function connectRtc(prepareVideo=false){
  const owner=demo.ws;
  const responseConfig=await fetch('/api/rtc-config');if(!responseConfig.ok)throw Error('媒体配置读取失败：'+responseConfig.status);
  const {playoutMs,retryConnectedMedia,preferUdpRelay,adaptivePlayout,smartRouting,tcpBuffer,relayRecovery,statsTimeout,playoutMeter,framePairs,wakeDelivery,standbyRelease,pathProof,peerDeadline,mediaGrace,mainTrial,initialRoute,stallCooldown,...config}=await responseConfig.json();
  if(owner!==demo.ws||leaving)return;
  $('#connect-banner')?.classList.remove('hidden');
  const route=new URLSearchParams(location.search).get('rtc_route');
  const attempt=AvatarTransport.routeAttempt(reconnectAttempts,retryConnectedMedia,controlOnlyRetry,route);
  const control=controlOnlyRetry;
  const recovered=relayRecovery===true && relayRetry;
  controlOnlyRetry=false;
  relayRetry=false;
  const mainRequest=mainTrial?AvatarTransport.mainApproval(mainTrial,reconnectAttempts,location):null;
  const policy=smartRouting?smartRoute.choose(config,reconnectAttempts,control,route,recovered):
    AvatarTransport.mediaRoute(config,attempt,route,navigator.userAgent.includes('Firefox/'),preferUdpRelay);
  const pc=demo.pc=new RTCPeerConnection(policy);
  latency.wakeDelivery?.clear();
  latency.wakeDelivery=smartRouting&&playoutMeter===true&&wakeDelivery===true&&
    location.origin==='https://127.0.0.1:6445'&&typeof window.AvatarCaptureSession.WakeDelivery==='function'
    ? new window.AvatarCaptureSession.WakeDelivery() : null;
  if(smartRouting){
    if(playoutMeter===true && location.origin==='https://127.0.0.1:6445')
      window.AvatarPerformance?.tracePlayout?.(pc,framePairs===true);
    if(relayRecovery===true && statsTimeout===true)window.AvatarPerformance.protectStats(pc);
    if(relayRecovery===true && stallCooldown===true && location.origin==='https://127.0.0.1:6445')
      window.AvatarPerformance.protectStall(pc);
    smartRoute.attach(pc,performance.now());
    const standby=()=>demo.pc===pc && demo.ws===owner && !leaving && !document.hidden &&
      !reconnectAttempts && demo.ready && demo.wakeState==='waiting' && !demo.provider &&
      !retryQuota && pc.connectionState==='connected' && AvatarTransport.idle(demo);
    const promote=tier=>reconnectMedia(tier===1?'尝试 UDP 中继':'UDP 已恢复，重新选择线路',true,tier===1,
          relayRecovery===true&&standbyRelease===true&&location.origin==='https://127.0.0.1:6445');
    if(pathProof===true){
      // Without this trial's client and validation origin keep the working stream.
      demo.checkRoute=null;
      if(location.origin==='https://127.0.0.1:6445'&&relayRecovery===true&&
         typeof window.AvatarPathProof?.watch==='function'){
        const proof=demo.pathProof=window.AvatarPathProof.watch({
          controller:smartRoute,pc,eligible:()=>standby()&&demo.listening===true&&owner.readyState===WebSocket.OPEN,
          transport:AvatarTransport,config,upgrade:promote,receipt:standbyRelease===true,
          send:message=>{
            if(owner!==demo.ws||owner.readyState!==WebSocket.OPEN)throw Error('控制连接已更换');
            owner.send(JSON.stringify(message));
          }
        });
        demo.checkRoute=proof.check;
      }
    }else{
      demo.checkRoute=()=>smartRoute.check(pc,performance.now(),standby,
        ()=>AvatarTransport.probeUdp(config),promote,
        relayRecovery===true?()=>AvatarTransport.probeUdpRelay(config):null);
    }
  }
  // Let the dedicated gateway open its encoder while the browser gathers ICE.
  if(prepareVideo && demo.avatarId==='peizong')send({type:'prepare_video'});
  pc.addEventListener('icecandidateerror',e=>{
    if(e.errorCode===486&&demo.pc===pc&&!demo.ready)retryQuota=true;
  });
  const media=new MediaStream();$('#avatar').srcObject=media;
  pc.ontrack=event=>{if(demo.pc!==pc)return;media.addTrack(event.track);
    AvatarTransport.bindReceiver(pc,event.receiver,playoutMs,adaptivePlayout,tcpBuffer);
    if(event.track.kind==='audio')attachReplyMeter(demo.mic);};
  let deadline=null;
  if(smartRouting===true&&relayRecovery===true&&peerDeadline===true&&location.origin==='https://127.0.0.1:6445'){
    const retry=()=>reconnectMedia('媒体连接已断开'), stable=()=>{reconnectAttempts=0;};
    deadline=mediaGrace===true&&window.AvatarMediaGrace
      ? window.AvatarMediaGrace.bind(AvatarTransport,pc,()=>!leaving&&demo.pc===pc&&demo.ws===owner,
          retry,stable,conversationOwner,demo,$('#avatar'),media)
      : AvatarTransport.peerDeadline(pc,()=>!leaving&&demo.pc===pc&&demo.ws===owner,retry,stable);
  }
  if(deadline)demo.peerDeadline=deadline;
  const initial=smartRouting&&initialRoute===true&&location.origin==='https://127.0.0.1:6445'
    ? AvatarTransport.initialReporter(pc,owner,demo.session,()=>demo.pc===pc&&demo.ws===owner&&!leaving)
    : null;
  pc.onconnectionstatechange=()=>{
    if(demo.pc!==pc)return;
    const isConn=pc.connectionState==='connected';
    deadline?.observe();
    if(demo.pc!==pc)return;
    if(!isConn){demo.pathProof?.interrupt();initial?.interrupt();}
    const fpsLabel=demo.settings?.lipsync_backend==='musetalk'?'25fps MuseTalk':'50fps DiT-v2';
    $('#rtc').textContent=isConn?('1080×1920 · '+fpsLabel+' 已连接'):'音视频：'+pc.connectionState;
    demo.ready=isConn;
    stage.classList.toggle('media-live',isConn);
    if(isConn){demo.connectionHint='';retryQuota=false;clearTimeout(handshakeTimer);}
    updateControls();
    if(isConn){
      if(initial)void initial();
      clearTimeout(connectDeadline);clearTimeout(disconnectTimer);
      // A WebSocket ready message does not mean ICE recovered. Bound rapid reconnect loops.
      if(!deadline&&reconnectAttempts)setTimeout(()=>{
        if(demo.pc===pc&&pc.connectionState==='connected')reconnectAttempts=0;
      },20000);
      $('#reconnect').hidden=true;$('#connect-banner')?.classList.add('hidden');error('');
      if(['连接中','准备连接'].includes($('#state').textContent))state('已连接');
      setTimeout(()=>{if(demo.pc===pc&&pc.connectionState==='connected')tryAutoEnterHolo();},260);
    }
    else if(pc.connectionState==='failed')reconnectMedia('媒体连接失败');
    else if(!deadline&&pc.connectionState==='disconnected'){clearTimeout(disconnectTimer);disconnectTimer=setTimeout(()=>{if(demo.pc===pc&&pc.connectionState==='disconnected')reconnectMedia('媒体连接已断开');},6000);}
  };
  pc.addTransceiver('audio',{direction:'recvonly'});pc.addTransceiver('video',{direction:'recvonly'});
  await pc.setLocalDescription(await pc.createOffer());
  const connMs=smartRouting&&smartRoute.tier<2?5500:attempt?18000:10000;
  await AvatarTransport.waitForCandidates(pc,!!attempt,policy.iceTransportPolicy==='relay');
  const verifiedMain42=mainRequest && await mainRequest;
  if(owner!==demo.ws||demo.pc!==pc||leaving)return;
  const response=await fetch('/api/offer',{method:'POST',headers:{'Content-Type':'application/json','X-Demo-Session':demo.session},body:JSON.stringify(verifiedMain42?{type:pc.localDescription.type,sdp:pc.localDescription.sdp,verifiedMain42:true}:pc.localDescription)});
  if(!response.ok)throw Error('音视频协商失败：'+response.status);
  await pc.setRemoteDescription(await response.json());
  if(demo.pc===pc&&pc.connectionState!=='connected')connectDeadline=setTimeout(()=>{if(demo.pc===pc&&pc.connectionState!=='connected')reconnectMedia('媒体连接超时');},connMs);
}
function waitListener(mic){
  return capture.waitForReady(mic,id=>send({type:'listen',listen_id:id}));
}
function stopMic(preserveIntent=false){
  demo.pathProof?.interrupt();
  capture.stop();
  latency.wakeDelivery?.clear();
  demo.mic=null;demo.micDb=-100;demo.listening=false;
  latency.reset();
  if(!preserveIntent){demo.wantMic=false;savePreference('xiaolin_auto_mic','0');}
  refreshMicMeterUI();updateControls();
}
function captureLost(){
  stopMic(true);
  if(demo.ws?.readyState===WebSocket.OPEN)send({type:'stop'});
  state('麦克风已断开');error('请检查麦克风后，轻触屏幕重新开启');
  $('#sound-prompt')?.classList.remove('hidden');
}
async function startMic({autoRestore=false}={}){
  if(demo.mic){
    if(!autoRestore){stopMic();send({type:'stop'});}
    return;
  }
  const {ws,pc}=demo;
  const connected=()=>!leaving&&demo.ws===ws&&demo.pc===pc&&ws?.readyState===WebSocket.OPEN;
  if(!connected()||pc?.connectionState!=='connected')throw Error('请等待音视频连接完成');
  demo.wantMic=true;
  if(!autoRestore)savePreference('xiaolin_auto_mic','1');
  const agc=Boolean(demo.settings?.mic_agc_enabled);
  try{
    await capture.start({
      owner:ws,connected,ended:captureLost,
      acquire:()=>navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:agc}}),
      prepare:async mic=>{
        const {stream}=mic;
        if(!autoRestore)await sound(true);
        if(!mic.active())return;
        if(!await capture.openGraph(mic,demo.packetMs))return;
        const settings=stream.getAudioTracks()[0]?.getSettings?.()||{};
        send({type:'capture_settings',aec:settings.echoCancellation===true,ns:settings.noiseSuppression===true,agc:settings.autoGainControl===true});
        demo.listening=false;
        if(!await waitListener(mic)||!mic.active())return;
        demo.mic=mic;
        attachReplyMeter(mic);
        capture.listen(mic,{
          listening:()=>demo.mic===mic&&demo.listening,
          ready:()=>demo.ready,
          floor:()=>demo.settings?.listen_db_threshold??-40,
          volume:db=>{
            demo.micDb=db;
            if(demo.peerDeadline?.input&&db>=(demo.settings?.listen_db_threshold??-40))demo.peerDeadline.input();
            if(demo.pathProof&&db>=(demo.settings?.listen_db_threshold??-40))demo.pathProof.interrupt();
            refreshMicMeterUI();
          },
          latency,send:pcm=>ws.send(pcm)
        });
        state('待唤醒·'+currentWakeWord());error('');refreshMicMeterUI();updateControls();
      }
    });
  }catch(reason){
    if(connected()&&!capture.current){
      if(demo.listening)send({type:'stop'});
      stopMic(autoRestore);
    }
    throw reason;
  }
}

/* ================= FAY & TASK PRESETS (AUTO-COMPATIBLE WITH 6444 & 6445) ================= */
const taskWrap=$('#fay-task-wrap');
const taskPicker=$('#fay-task');
const taskStatus=$('#fay-task-status');
let taskSaving=false,taskStatusTimer;

function showTaskStatus(message,clearAfter=0){
  clearTimeout(taskStatusTimer);
  if(taskStatus)taskStatus.textContent=message;
  if(clearAfter)taskStatusTimer=setTimeout(()=>{if(taskStatus)taskStatus.textContent='';},clearAfter);
}
function applyFaySummary(fay){
  if(!fay||fay.avatar_id&&fay.avatar_id!==demo.avatarId)return;
  demo.fay=fay;
  if(fay.persona_name)$('#persona-name').textContent=fay.persona_name;
  $('#mcp-count-badge').textContent=String(fay.mcp_tool_count||0);
  if((demo.avatarId||'xiaolin')==='xiaolin'&&fay.profile_presets?.['任务']){
    taskWrap?.classList.remove('hidden');
    if(taskPicker&&!taskSaving){
      taskPicker.value=fay.profile_presets['任务'];
      taskPicker.disabled=false;
    }
  }else{
    taskWrap?.classList.add('hidden');
  }
  renderHoloSamples();
}

function controlConnect(){
  if(leaving)return;
  retryQuota=false;
  connectionNotice('准备连接','正在连接语音服务…');
  let wsGotReady=false;
  let ws;
  try{
    ws=demo.ws=new WebSocket((location.protocol==='https:'?'wss://':'ws://')+location.host+'/ws');
  }catch{
    connectionNotice('暂时无法连接','浏览器未能建立语音连接，请检查站点权限后重试',true);
    return;
  }
  clearTimeout(handshakeTimer);
  handshakeTimer=setTimeout(()=>{
    if(demo.ws===ws&&!demo.ready)reconnectMedia(retryQuota?'中继通道繁忙':'连接超时');
  },24000);
  ws.onmessage=async message=>{
    if(demo.ws!==ws||leaving)return;
    const event=JSON.parse(message.data);
    if(event.type==='route_answer'){demo.pathProof?.answer(event);return;}
    demo.pathProof?.signal(event);
    demo.events.push(event);if(demo.events.length>300)demo.events.shift();
    if(event.type==='playing')$('#metrics').textContent='首包到服务端播放 '+Math.round(event.pcm_to_play_ms)+' ms';
    latency.event(event,(demo.mic?.context.currentTime??0)*1000,performance.now());
    if(event.type==='ready'){
      demo.kiosk=event.kiosk===true;
      demo.packetMs=[20,40].includes(event.mic_packet_ms)?event.mic_packet_ms:100;
      const seedOption=$('#seed-option');
      if(seedOption){
        seedOption.disabled=!event.seeduplex_available;
        seedOption.textContent=event.seeduplex_available?'豆包 Seeduplex 3.0（仅麦克风）':'豆包 Seeduplex 3.0（待鉴权）';
      }
      wsGotReady=true;demo.session=event.session_id;demo.takeoverPending=false;const cleanUrl=new URL(location.href);cleanUrl.searchParams.delete('takeover');history.replaceState(null,'',cleanUrl);
      applyAvatarState(event.avatar_id||event.settings?.avatar_id,event.avatars,event.voice,event);applySettings(event.settings);applyFaySummary(event.fay);
      state('准备连接');
      connectionNotice('音视频连接中','正在建立音视频连接…');
      try{await connectRtc(event.prepare_video===true);}catch(reason){if(demo.ws===ws)reconnectMedia(retryQuota?'中继通道繁忙':reason.message);}
    }else if(event.type==='provider_ready'){
      demo.provider=true;
      state(event.model==='fay-agent'?'Fay认知已就绪':'实时语音已就绪');
      updateControls();
    }else if(event.type==='provider_stopped'){
      stopCaption(true);
      demo.provider=false;demo.speaking=false;demo.thinking=false;demo.coordinating=false;demo.userSpeaking=false;
      if(!event.listening){
        demo.listening=false;state('已待机');
        // An earlier stop can be acknowledged while a new listen is pending.
        if(demo.mic)stopMic();
      }
      updateControls();
    }else if(event.type==='listen_ready'){
      if(capture.acknowledge(event.listen_id)){demo.listening=true;updateControls();}
    }
    else if(event.type==='wake_detected'){touchActivity();state('正在唤醒');error('');}
    else if(event.type==='wake_state'){
      demo.wakeState=event.state;demo.listening=event.listening;
      if(event.state==='awake')touchActivity();
      const word=event.word||currentWakeWord();
      const labels={waiting:'待唤醒·'+word,checking:'识别唤醒词…',awake:'已唤醒·对话中',off:'监听已停'};
      const longLabels={waiting:'等待唤醒：'+word,checking:'正在检查唤醒词',awake:'已唤醒，可以直接说话',off:'唤醒监听已停止'};
      $('#wake-state').textContent=longLabels[event.state]||event.state;
      state(labels[event.state]||event.state);
      if(event.state==='waiting'){demo.speaking=false;demo.thinking=false;demo.coordinating=false;demo.userSpeaking=false;refreshMicMeterUI();}
      updateControls();
    }else if(event.type==='speech_started'){
      touchActivity();clearTimeout(demo.postPlayTimer);demo.lastPlaybackEndedAt=0;demo.bargeHitUntil=0;
      demo.userSpeaking=true;demo.thinking=false;demo.coordinating=false;demo.speaking=false;
      stopCaption(true);
      const id=event.item_id?'voice-item-'+event.item_id:'voice-'+(++demo.voiceCounter);
      demo.voiceRows.push(id);row('user','正在识别…',id);state('正在聆听');refreshMicMeterUI();updateControls();
    }else if(event.type==='speech_stopped'){touchActivity();demo.userSpeaking=false;demo.thinking=true;state('思考中');updateControls();}
    else if(event.type==='transcription_failed'){
      const id=event.item_id?'voice-item-'+event.item_id:demo.voiceRows.shift();
      demo.voiceRows=demo.voiceRows.filter(x=>x!==id);
      demo.userSpeaking=false;demo.thinking=false;demo.coordinating=false;demo.speaking=false;
      if(id&&demo.rows.has(id))row('user','未能识别，请再说一次',id);
      state('请再说一次');refreshMicMeterUI();updateControls();
    }else if(event.type==='user_text'){
      touchActivity();
      const id=event.item_id?'voice-item-'+event.item_id:demo.voiceRows.shift();
      demo.voiceRows=demo.voiceRows.filter(x=>x!==id);
      row('user',event.text,id);
    }else if(event.type==='response_started'){
      demo.pendingResponseId=event.response_id;
      touchActivity();clearTimeout(demo.postPlayTimer);demo.lastPlaybackEndedAt=0;
      beginCaption(event.response_id);
      demo.speaking=true;demo.thinking=true;demo.coordinating=false;state('正在回答');refreshMicMeterUI();updateControls();
    }else if(event.type==='assistant_delta'){
      const element=demo.rows.get(event.response_id);
      const cur=element?element.querySelector('span').textContent:'';
      row('assistant',cur+event.text,event.response_id);
    }else if(event.type==='assistant_text'){
      row('assistant',event.text,event.response_id);
      if(captionTrack?.id===event.response_id){captionTrack.complete=true;captionTrack.dirty=true;}
    }else if(event.type==='subtitle_cue'){
      addCaptionCue(event);
    }else if(event.type==='subtitle_progress'){
      updateCaption(event);
    }else if(event.type==='playing'){
      touchActivity();clearTimeout(demo.postPlayTimer);demo.lastPlaybackEndedAt=0;
      updateCaption(event);
      demo.speaking=true;demo.thinking=false;demo.coordinating=false;state('播报中');refreshMicMeterUI();updateControls();
    }else if(event.type==='playback_done'){
      touchActivity();clearTimeout(demo.postPlayTimer);demo.lastPlaybackEndedAt=performance.now();
      demo.speaking=false;demo.thinking=false;demo.coordinating=false;refreshMicMeterUI();updateControls();
      demo.postPlayTimer=setTimeout(refreshMicMeterUI,460);
      state(demo.mic?(demo.wakeState==='awake'?'已唤醒·对话中':('待唤醒·'+currentWakeWord())):'可继续提问');
      updateCaption(event);
    }else if(event.type==='response_done'){
      if(['provider_cancelled','empty_response'].includes(event.status)){
        if(event.response_id!==demo.pendingResponseId||demo.userSpeaking)return;
        demo.speaking=false;demo.thinking=false;demo.coordinating=false;
        stopCaption(true);latency.reset();refreshMicMeterUI();updateControls();
        state(demo.listening?'请继续说，我在听':'请重新提问');
        return;
      }
      updateCaption(event);demo.lastResponse=event;
    }else if(event.type==='interrupted'){
      touchActivity();clearTimeout(demo.postPlayTimer);demo.lastPlaybackEndedAt=0;demo.bargeHitUntil=0;
      demo.speaking=false;demo.thinking=false;demo.coordinating=false;demo.userSpeaking=false;refreshMicMeterUI();updateControls();
      state(demo.mic?(demo.wakeState==='awake'?'请说出您的问题':('待唤醒·'+currentWakeWord())):'已打断');
      stopCaption(true);
    }else if(event.type==='avatar_changed'){
      demo.speaking=false;demo.thinking=false;demo.coordinating=false;demo.userSpeaking=false;stopCaption(true);
      applyAvatarState(event.avatar_id||event.settings?.avatar_id,event.avatars,event.voice,event);applySettings(event.settings);applyFaySummary(event.fay);
    }else if(event.type==='settings_changed'){
      reconnectAttempts=0;if(event.avatar_id||event.avatars)applyAvatarState(event.avatar_id||event.settings?.avatar_id,event.avatars,event.voice,event);applySettings(event.settings);applyFaySummary(event.fay);
      if($('#settings-message'))$('#settings-message').textContent='已保存，下一轮使用新配置';
    }else if(event.type==='fay_synced'){
      applyFaySummary(event.fay);
    }else if(event.type==='coordinating'){demo.coordinating=true;demo.thinking=true;updateControls();state(event.public_search?'正在联网核实…':'能力调用中');}
    else if(event.type==='capability_result'){demo.lastCapability=event.result;}
    else if(event.type==='gesture'||event.type==='gesture_state'){
      const labels=GESTURE_LABELS;
      $('#gesture-state').textContent=labels[event.gesture]||'自然待机';
    }else if(event.type==='error'){
      demo.speaking=false;demo.thinking=false;demo.coordinating=false;updateControls();
      stopCaption();
      error(event.message);state('请检查提示');
      const viewingLogs=!$('#workbench-drawer').classList.contains('hidden')&&demo.activeView==='logs';
      if(viewingLogs)refreshLogs().catch(()=>{});
      else{demo.unreadErrors++;updateErrorBadge();}
    }
  };
  ws.onclose=event=>{
    if(demo.ws!==ws)return;
    if(event.code===4001){
      clearTimeout(handshakeTimer);clearTimeout(connectDeadline);clearTimeout(disconnectTimer);
      releaseMedia();
      connectionNotice('展台使用中','请关闭其他正在展示的窗口，再点击重连',true);
      return;
    }
    if(!wsGotReady){reconnectMedia('暂时无法连接语音服务');return;}
    reconnectMedia('控制连接已断开',true);
  };
  ws.onerror=()=>{if(demo.ws===ws&&wsGotReady)error('控制连接失败，正在尝试恢复');};
}

async function askViaStage(text){
  const current=conversationOwner();
  const q=String(text||'').trim();
  if(!q)return;
  if(!demo.session||demo.ws?.readyState!==WebSocket.OPEN){error('控制连接尚未就绪');return;}
  if(seedVoice()){state('豆包模式请使用麦克风提问');return;}
  demo.pathProof?.interrupt();
  try{
    if(!demo.soundUnlocked||$('#avatar').muted){try{await sound(true);}catch{}}
    if(!current()||demo.ws?.readyState!==WebSocket.OPEN)return;
    stopCaption(true);
    error('');row('user',q);demo.thinking=true;demo.coordinating=false;updateControls();
    send({type:'text',text:q});state('正在回答');
  }catch(reason){error(reason.message);}
}

$('#question').onsubmit=async event=>{
  event.preventDefault();
  const text=$('#text').value.trim();if(!text)return;
  $('#text').value='';
  await askViaStage(text);
};
$('#sound').onclick=()=>sound().catch(reason=>error(reason.message));
$('#sound-prompt').onclick=()=>activateHoloSession();
stage.addEventListener('click',e=>{
  if(demo.soundUnlocked&&demo.mic)return;
  if(e.target.closest('button, input, select, textarea, a, #workbench-drawer, #fay-modal, #admin-hover-bar, #holo-ambient, #holo-samples'))return;
  activateHoloSession();
});
$('#avatar').ondblclick=()=>toggleFullscreen();
$('#mic').onclick=()=>{
  startMic().catch(reason=>error(reason.message));
};
function triggerManualInterrupt(){
  demo.pathProof?.interrupt();
  stopCaption(true);
  demo.speaking=false;demo.coordinating=false;demo.thinking=false;updateControls();
  try{send({type:'interrupt'});}catch(reason){error(reason.message);}
}
$('#interrupt').onclick=triggerManualInterrupt;
$('#holo-bottom-tip')?.addEventListener('click',()=>{
  if(!demo.soundUnlocked||!demo.mic){activateHoloSession();return;}
  if(demo.speaking||demo.coordinating||demo.thinking)triggerManualInterrupt();
});
$('#stop').onclick=()=>{stopMic();send({type:'stop'});};
$('#sleep').onclick=()=>send({type:'sleep'});
$('#reconnect').onclick=()=>{
  clearTimeout(reconnectTimer);reconnectTimer=null;
  clearTimeout(connectDeadline);clearTimeout(disconnectTimer);
  demo.takeoverPending=false;reconnectAttempts=0;$('#reconnect').hidden=true;error('');
  clearTimeout(handshakeTimer);
  releaseMedia();
  $('#rtc').textContent='正在重新连接…';controlConnect();
};
addEventListener('pageshow',event=>{if(event.persisted&&leaving){
  leaving=false;reconnectTimer=null;reconnectAttempts=0;controlConnect();
}});
addEventListener('pagehide',()=>{leaving=true;clearTimeout(handshakeTimer);clearTimeout(reconnectTimer);clearTimeout(connectDeadline);clearTimeout(disconnectTimer);releaseMedia();});

$('#error').onclick=()=>{if($('#error').textContent.trim())openWorkbench('logs','error');};

const flagNames=['coordinator_enabled','mcp_enabled','knowledge_enabled','memory_enabled','gestures_enabled'];
function updateErrorBadge(){
  const badge=$('#error-count-badge');if(!badge)return;
  badge.textContent=String(demo.unreadErrors);
  badge.classList.toggle('hidden',demo.unreadErrors<=0);
}
function setSelectValue(selector,val){
  const el=$(selector);if(!el)return;
  const str=String(val);
  if(![...el.options].some(o=>o.value===str)){
    const opt=document.createElement('option');opt.value=str;opt.textContent=str;el.append(opt);
  }
  el.value=str;
}
function updateVadSliderUI(ms){
  const val=Number(ms)===300?300:Math.max(400,Math.min(2500,Number(ms)||600));
  if($('#vad-silence-range'))$('#vad-silence-range').value=String(val);
  const label=val<=650?'灵敏':(val<=1050?'标准':'从容');
  if($('#vad-silence-val'))$('#vad-silence-val').textContent=val+' ms · '+label;
  for(const btn of document.querySelectorAll('[data-vad-ms]'))btn.classList.toggle('active',Number(btn.dataset.vadMs)===val);
}
function updateDbThresholdUI(listenDb,bargeDb){
  const l=Math.max(-60,Math.min(-20,Number(listenDb)??-40));
  const b=Math.max(-38,Math.min(-10,Number(bargeDb)??-24));
  if($('#listen-db-range'))$('#listen-db-range').value=String(l);
  if($('#barge-db-range'))$('#barge-db-range').value=String(b);
  if($('#listen-db-val'))$('#listen-db-val').textContent=l+' dBFS';
  if($('#barge-db-val'))$('#barge-db-val').textContent=b+' dBFS';
  if($('#listen-db-mark'))$('#listen-db-mark').style.left=Math.max(0,Math.min(100,((l+65)/65)*100)).toFixed(1)+'%';
  if($('#barge-db-mark'))$('#barge-db-mark').style.left=Math.max(0,Math.min(100,((b+65)/65)*100)).toFixed(1)+'%';
  refreshMicMeterUI();
}
function applySettings(config){
  if(!config||config.avatar_id&&config.avatar_id!==demo.avatarId)return;
  if(Number.isSafeInteger(config.revision)&&Number.isSafeInteger(demo.settings?.revision)&&
     config.revision<demo.settings.revision)return;
  if(demo.settings&&demo.settings.model!==config.model){
    latency.reset();latency.wakeDelivery?.clear();
    $('#metrics').textContent='';
  }
  demo.settings=config;
  const mode=config.dialogue_mode||'qwen_realtime';
  $('#current-model').textContent=mode==='fay_agent'?'Fay':modelLabel(config.model);
  const voiceOnly=seedVoice(config.model);
  $('#text').disabled=voiceOnly;
  $('#text').placeholder=voiceOnly?'豆包模式请使用麦克风提问':'输入调试问题直接提问…';
  $('#holo-samples').classList.toggle('hidden',voiceOnly && demo.avatarId!=='peizong');
  updateControls();
  $('#current-engine').textContent=mode==='fay_agent'?'模式 B · Fay 完整认知引擎':'模式 A · 极速实时语音 + Fay同步';
  $('#model-choice').value=config.model;
  $('#lipsync-choice').value=config.lipsync_backend||'wav2lip';
  $('#dialogue-mode-choice').value=mode;
  modelNote();
  $('#mode-qwen').classList.toggle('active',mode==='qwen_realtime');
  $('#mode-fay').classList.toggle('active',mode==='fay_agent');
  for(const name of flagNames)$('#'+name).checked=config[name];
  const labels={mcp_enabled:'Fay MCP',knowledge_enabled:'知识库',memory_enabled:'记忆',gestures_enabled:'手势'};
  const enabled=Object.keys(labels).filter(key=>config.coordinator_enabled&&config[key]).map(key=>labels[key]);
  $('#capability-status').textContent=(mode==='fay_agent'?'当前处于 Fay 认知引擎模式 · ':'')+(enabled.length?'模型协同：'+enabled.join(' / '):'纯语音模式 · 能力协同已关闭');
  const vadMs=config.vad_silence_ms??600;
  const thr=Number(config.vad_threshold??0.65);
  const barge=Boolean(config.barge_in_enabled);
  const wakeMs=config.wake_silence_ms??900;
  const idleSec=config.idle_timeout_seconds??30;
  const listenDb=config.listen_db_threshold??-40;
  const bargeDb=config.barge_in_db_threshold??-24;
  const agc=Boolean(config.mic_agc_enabled);
  const wakeWordSpec=config.wake_word||primaryWakeWord();
  updateVadSliderUI(vadMs);
  updateDbThresholdUI(listenDb,bargeDb);
  syncWakeWordUI(wakeWordSpec,true);
  if($('#barge_in_enabled'))$('#barge_in_enabled').checked=barge;
  if($('#mic_agc_enabled'))$('#mic_agc_enabled').checked=agc;
  setSelectValue('#vad-threshold-choice',thr.toFixed(2));
  setSelectValue('#wake-silence-choice',wakeMs);
  setSelectValue('#idle-timeout-choice',idleSec);
  if($('#current-vad-summary'))$('#current-vad-summary').textContent='唤醒“'+primaryWakeWord(wakeWordSpec)+'” · '+(voiceOnly?'豆包自动断句':vadMs+'ms')+' · 收音'+listenDb+'dB · '+(barge?('插话'+bargeDb+'dB'):'口令打断'+bargeDb+'dB')+' · '+(idleSec>0?idleSec+'s休眠':'常驻');
}

// Workbench responses and detached controls belong to the same control
// connection and role that created them. The media peer may still be starting.
let capabilityRead=0,logRead=0,knowledgeSaving=false;
const knowledgeLabels=['knowledge-desc','add-knowledge','refresh-capabilities'].map(id=>{
  const element=$('#'+id);
  return [element,element?.textContent];
});
function setKnowledgeAccess(writable){
  for(const key of ['#knowledge-title','#knowledge-content','#add-knowledge']){
    const field=$(key);
    if(field)field.disabled=!writable;
  }
}
function clearWorkbench(){
  capabilityRead++;logRead++;knowledgeSaving=false;
  demo.capabilities=demo.settings=demo.fay=null;
  demo.unreadErrors=0;updateErrorBadge();
  clearTimeout(taskStatusTimer);taskSaving=false;
  if(taskPicker){taskPicker.value='';taskPicker.disabled=false;}
  taskWrap?.classList.add('hidden');
  $('#fay-modal')?.classList.add('hidden');
  const frame=$('#fay-frame');
  if(frame&&frame.getAttribute('src')!=='about:blank')frame.src='about:blank';
  for(const id of ['knowledge-documents','audit','logs-summary','logs-list','retrieval-models',
                   'memory-count','knowledge-message','settings-message','voice-settings-message',
                   'current-vad-summary','mcp-count-badge','error']){
    const el=$('#'+id);
    if(el)el.textContent='';
  }
  if(taskStatus)taskStatus.textContent='';
  for(const name of ['#knowledge-content','#knowledge-title','#wake-word-input']){
    const input=$(name);
    if(input)input.value='';
  }
  for(const [el,label] of knowledgeLabels)if(el)el.textContent=label;
  setKnowledgeAccess(false);
  for(const name of ['#save-voice-settings','#reset-voice-defaults','#save-model-settings']){
    const button=$(name);
    if(button)button.disabled=false;
  }
  for(const button of document.querySelectorAll('[data-avatar-switch]'))button.disabled=false;
  if($('#avatar-choice'))$('#avatar-choice').disabled=false;
}

function controlHeaders(){
  const headers={'X-Demo-Session':demo.session,'X-Demo-Avatar':demo.avatarId};
  const revision=demo.settings?.revision;
  if(Number.isSafeInteger(revision))headers['X-Demo-Revision']=String(revision);
  return headers;
}
async function api(path,options={}){
  if(!demo.session||demo.ws?.readyState!==WebSocket.OPEN)throw Error('控制会话未就绪');
  const response=await fetch(path,{...options,headers:{'Content-Type':'application/json',...options.headers,...controlHeaders()}});
  if(!response.ok)throw Error(await response.text());
  return response.json();
}

async function switchDialogueMode(targetMode){
  if(!demo.settings||demo.settings.dialogue_mode===targetMode)return;
  const active=conversationOwner(false);
  try{
    const {revision,...payload}=demo.settings;
    payload.dialogue_mode=targetMode;
    state(targetMode==='fay_agent'?'切换 Fay…':'切换极速…');
    const updated=await api('/api/settings',{method:'POST',body:JSON.stringify(payload)});
    if(!active())return;
    applySettings(updated);
    state(targetMode==='fay_agent'?'Fay 认知模式':'极速语音模式');
  }catch(reason){if(active())error('模式切换失败：'+reason.message);}
}
$('#mode-qwen').onclick=()=>switchDialogueMode('qwen_realtime');
$('#mode-fay').onclick=()=>switchDialogueMode('fay_agent');

async function refreshCapabilities(){
  const active=conversationOwner(false),ticket=++capabilityRead;
  const current=()=>active()&&ticket===capabilityRead;
  let data;
  try{data=await api('/api/capabilities');}
  catch(reason){if(current())throw reason;return;}
  if(!current()||data.avatar_id&&data.avatar_id!==demo.avatarId)return;
  demo.capabilities=data;
  if(data.fay)applyFaySummary(data.fay);
  const release=data.knowledge_release;
  for(const [el,label] of knowledgeLabels)if(el)el.textContent=label;
  setKnowledgeAccess(!release&&!knowledgeSaving);
  if(release){
    if($('#knowledge-desc'))$('#knowledge-desc').textContent='数智化支撑中心资料由 Dify 统一维护，按审核版本发布。下方展示 MCP 检索来源与调用记录。';
    $('#add-knowledge').textContent='部门资料已封装';
    $('#refresh-capabilities').textContent='刷新记录';
    $('#retrieval-models').textContent='部门资料：Fay MCP + Dify；模糊查询使用硅基流动召回与按需重排；记忆 Embedding：'+data.embedding_model;
    $('#memory-count').textContent='Dify 已发布 '+release.card_count+' 条，版本 '+release.release_id+'。关联记忆 '+(data.counts.memory||0)+' 条；本地临时片段 '+(data.counts.knowledge||0)+' 条。';
  }else{
    $('#retrieval-models').textContent='Embedding：'+data.embedding_model+'；Rerank：'+data.rerank_model;
    $('#memory-count').textContent='关联记忆 '+(data.counts.memory||0)+' 条；知识片段 '+(data.counts.knowledge||0)+' 条。命名空间：'+data.namespace;
  }
  $('#knowledge-documents').replaceChildren();
  for(const doc of data.knowledge_documents){
    const item=document.createElement('div');item.className='doc';
    const title=document.createElement('span');title.textContent=doc.title;
    const remove=document.createElement('button');remove.textContent='删除';
    remove.disabled=!!release;
    remove.onclick=async()=>{
      if(release||!active()||demo.capabilities!==data||!remove.isConnected||remove.disabled)return;
      remove.disabled=true;
      try{
        await api('/api/knowledge/'+encodeURIComponent(doc.id),{method:'DELETE'});
        if(active()&&demo.capabilities===data)await refreshCapabilities();
      }catch(reason){
        if(active()&&demo.capabilities===data)$('#knowledge-message').textContent=reason.message;
      }finally{
        if(active()&&demo.capabilities===data)remove.disabled=false;
      }
    };
    item.append(title,remove);$('#knowledge-documents').append(item);
  }
  const names={attendance_result:'打卡结果',mcp_result:'MCP调用',coordinated:'能力规划',knowledge_retrieved:'知识检索',memory_retrieved:'记忆检索',memory_saved:'记忆已保存',gesture_started:'动作开始'};
  $('#audit').textContent=data.audit.map(row=>new Date(row.created*1000).toLocaleTimeString()+' '+(names[row.event]||row.event)+' '+row.data).join('\n');
}

/* Workbench Drawer */
const VIEW_NAMES=['chat','voice','model','knowledge','logs'];
function switchView(view){
  const target=!demo.kiosk&&VIEW_NAMES.includes(view)?view:'chat';
  demo.activeView=target;
  for(const name of VIEW_NAMES)$('#'+name+'-view').classList.toggle('hidden',name!==target);
  for(const other of document.querySelectorAll('[data-view]'))other.classList.toggle('selected',other.dataset.view===target);
  if(target==='knowledge')refreshCapabilities().catch(reason=>$('#knowledge-message').textContent=reason.message);
  if(target==='logs'){
    demo.unreadErrors=0;updateErrorBadge();
    refreshLogs().catch(reason=>$('#logs-summary').textContent='日志读取失败：'+reason.message);
    refreshCapabilities().catch(()=>{});
  }
}
function openWorkbench(view='chat',logFilter=null){
  ensureNotNativeFullscreen().then(()=>{
    revealAdmin(true);
    $('#workbench-drawer').classList.remove('hidden');
    if(logFilter){
      demo.logFilter=logFilter;
      for(const btn of document.querySelectorAll('[data-log-filter]'))btn.classList.toggle('active',btn.dataset.logFilter===logFilter);
    }
    switchView(view);
  });
}
function closeWorkbench(){
  $('#workbench-drawer').classList.add('hidden');
  if(!hasConsoleParam)stage.classList.remove('admin-revealed');
}
$('#workbench-btn').onclick=()=>openWorkbench('chat');
$('#close-workbench').onclick=closeWorkbench;
$('#workbench-drawer').onclick=e=>{if(e.target===$('#workbench-drawer'))closeWorkbench();};
for(const button of document.querySelectorAll('[data-view]'))button.onclick=()=>switchView(button.dataset.view);

const LOG_STATUS_MAP={
  completed:['正常播完',''],
  interrupted_voice:['语音打断','interrupted'],
  interrupted_manual:['手动打断','interrupted'],
  superseded:['新问题替代','interrupted'],
  provider_cancelled:['模型取消','warn'],
  empty_response:['没有语音回复','warn'],
  idle_sleep:['进入待机','interrupted'],
  stopped:['停止会话','interrupted'],
  disconnected:['连接关闭','interrupted'],
  failed:['异常失败','error'],
  error:['错误事件','error'],
  warn:['告警事件','warn'],
  running:['进行中',''],
  ok:['系统状态',''],
};
function makeLogCard(entry){
  const card=document.createElement('div');
  const [label,cls]=LOG_STATUS_MAP[entry.status]||[entry.status||'记录',entry.level==='error'?'error':(entry.level==='warn'?'warn':'')];
  card.className='log-card'+(cls?' '+cls:'');
  const head=document.createElement('div');head.className='log-card-head';
  const left=document.createElement('span');
  const badge=document.createElement('span');badge.className='log-status'+(cls?' '+cls:'');badge.textContent=label;
  const tag=document.createElement('span');tag.style.marginLeft='6px';
  tag.textContent=(entry.mode==='fay_agent'?'Fay':seedVoice(entry.model)?'豆包':'千问')+(entry.stage&&entry.stage!=='turn'?' · '+entry.stage:'');
  left.append(badge,tag);
  const ts=document.createElement('span');ts.textContent=entry.created?new Date(entry.created*1000).toLocaleString():'';
  head.append(left,ts);card.append(head);
  if(entry.user_text){const u=document.createElement('div');u.className='log-line';u.textContent='你：'+entry.user_text;card.append(u);}
  if(entry.assistant_text){const a=document.createElement('div');a.className='log-line';a.textContent=($('#persona-name')?.textContent||'小霖')+'：'+entry.assistant_text;card.append(a);}
  if(entry.error_message||entry.error_code){
    const e=document.createElement('div');e.className='log-err-msg';
    e.textContent=(entry.error_code?'['+entry.error_code+'] ':'')+(entry.error_message||'');
    card.append(e);
  }
  const d=entry.detail||{};
  const chips=[];
  if(d.input_to_pcm_ms!=null)chips.push('首音 '+Math.round(d.input_to_pcm_ms)+'ms');
  if(d.pcm_to_play_ms!=null)chips.push('进画面 '+Math.round(d.pcm_to_play_ms)+'ms');
  if(d.audio_seconds!=null&&Number(d.audio_seconds)>0)chips.push('音频 '+Number(d.audio_seconds).toFixed(1)+'s');
  if(d.interrupted_reason)chips.push(d.interrupted_reason);
  if(chips.length){
    const rowEl=document.createElement('div');rowEl.className='log-chips';
    for(const c of chips){const s=document.createElement('span');s.textContent='· '+c;rowEl.append(s);}
    card.append(rowEl);
  }
  if(Object.keys(d).length){
    const det=document.createElement('details');
    const sum=document.createElement('summary');sum.textContent='查看详情与堆栈';
    const pre=document.createElement('pre');pre.textContent=JSON.stringify(d,null,2);
    det.append(sum,pre);card.append(det);
  }
  return card;
}
async function refreshLogs(){
  const active=conversationOwner(false),ticket=++logRead;
  const current=()=>active()&&ticket===logRead;
  let data;
  try{data=await api('/api/logs?level='+encodeURIComponent(demo.logFilter)+'&limit=100');}
  catch(reason){if(current())throw reason;return;}
  if(!current())return;
  const counts=data.counts||{};
  $('#logs-summary').textContent='共 '+(counts.total||0)+' 条日志 · 对话 '+(counts.turns||0)+' 轮 · ❌ 异常 '+(counts.errors||0)+' · ⚡ 打断 '+(counts.interrupted||0);
  const list=$('#logs-list');list.replaceChildren();
  const entries=data.entries||[];
  if(!entries.length){
    const empty=document.createElement('div');empty.className='muted';empty.textContent='当前筛选条件下暂无日志记录';
    list.append(empty);return;
  }
  for(const item of entries)list.append(makeLogCard(item));
}
for(const btn of document.querySelectorAll('[data-log-filter]'))btn.onclick=()=>{
  demo.logFilter=btn.dataset.logFilter;
  for(const b of document.querySelectorAll('[data-log-filter]'))b.classList.toggle('active',b===btn);
  refreshLogs().catch(reason=>$('#logs-summary').textContent='日志读取失败：'+reason.message);
};
$('#refresh-logs').onclick=()=>refreshLogs().catch(reason=>$('#logs-summary').textContent='日志读取失败：'+reason.message);
$('#export-logs').onclick=async()=>{
  const active=conversationOwner(false);
  try{
    if(!demo.session)throw Error('控制会话未就绪');
    const resp=await fetch('/api/logs/export',{headers:controlHeaders()});
    if(!resp.ok)throw Error(await resp.text());
    const blob=await resp.blob();
    if(!active())return;
    const url=URL.createObjectURL(blob);
    const a=document.createElement('a');a.href=url;a.download='dialogue-logs.jsonl';a.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  }catch(reason){if(active())$('#logs-summary').textContent='导出失败：'+reason.message;}
};
$('#clear-logs').onclick=async()=>{
  if(!confirm('确认清空全部历史对话与异常日志吗？'))return;
  const active=conversationOwner(false);
  try{await api('/api/logs',{method:'DELETE'});if(active())await refreshLogs();}
  catch(reason){if(active())$('#logs-summary').textContent='清空失败：'+reason.message;}
};

/* Fay Native Console Modal */
function setFayTab(url){
  $('#fay-frame').src=url;
  $('#fay-open-tab').href=url;
  for(const btn of document.querySelectorAll('[data-fay-src]'))btn.classList.toggle('active',btn.dataset.faySrc===url);
}
function openFayModal(url){
  const active=conversationOwner(false);
  ensureNotNativeFullscreen().then(()=>{
    if(!active()||!demo.session)return;
    setFayTab(url);$('#fay-modal').classList.remove('hidden');
  });
}
async function syncFayFromBackend(){
  const active=conversationOwner(false);
  try{
    const summary=await api('/api/fay/sync',{method:'POST'});
    if(!active())return null;
    applyFaySummary(summary);return summary;
  }
  catch{return null;}
}
taskPicker?.addEventListener('change',async()=>{
  const active=conversationOwner(false);
  const requested=taskPicker.value;
  let current=demo.fay?.profile_presets?.['任务']||'';
  if(!requested||requested===current||taskSaving)return;
  taskSaving=true;
  taskPicker.disabled=true;
  showTaskStatus('正在保存到 Fay…');
  try{
    const native=await api('/fay/api/get-data',{method:'POST'});
    if(!active())return;
    const attributes=native.config?.attribute;
    if(!attributes)throw Error('无法读取 Fay 人设');
    const additional=String(attributes.additional||'');
    const taskLine=/^[^\S\r\n]*任务[^\S\r\n]*[=＝:：][^\S\r\n]*(?:部门接待|项目讲解|通用问答)[^\S\r\n]*$/gm;
    let hasTask=false;
    const replaced=additional.replace(taskLine,()=>{hasTask=true;return '任务='+requested;});
    const merged=hasTask?replaced:additional+(additional&&!additional.endsWith('\n')?'\n':'')+'任务='+requested;
    const body=new URLSearchParams({data:JSON.stringify({config:{attribute:{additional:merged}}})});
    const response=await fetch('/fay/api/submit',{method:'POST',body});
    if(!response.ok||(await response.json()).result!=='successful')throw Error('Fay 未确认保存');
    if(!active())return;
    current=requested;
    const summary=await syncFayFromBackend();
    if(!active())return;
    if(!summary){showTaskStatus('已保存，Fay 同步失败');return;}
    current=summary.profile_presets?.['任务']||current;
    showTaskStatus(current===requested?'已同步 Fay · 下一轮生效':'以 Fay 当前设置为准',3000);
  }catch(reason){
    if(!active())return;
    showTaskStatus('保存失败');
    error('任务预设保存失败：'+reason.message);
  }finally{
    if(active()){
      taskSaving=false;
      taskPicker.value=current;
      taskPicker.disabled=false;
    }
  }
});
async function closeFayModal(){
  $('#fay-modal').classList.add('hidden');
  $('#fay-frame').src='about:blank';
  await syncFayFromBackend();
}
$('#fay-persona-btn').onclick=()=>openFayModal('/fay/setting');
$('#fay-mcp-btn').onclick=()=>openFayModal('/Page3');
$('#open-fay-from-settings').onclick=()=>openFayModal('/fay/setting');
$('#open-mcp-from-settings').onclick=()=>openFayModal('/Page3');
$('#fay-sync-close').onclick=()=>closeFayModal();
$('#fay-modal').onclick=e=>{if(e.target===$('#fay-modal'))closeFayModal();};
for(const btn of document.querySelectorAll('[data-fay-src]'))btn.onclick=()=>setFayTab(btn.dataset.faySrc);
window.addEventListener('message',event=>{
  if(event.origin===location.origin&&event.source===$('#fay-frame')?.contentWindow&&
     !$('#fay-modal')?.classList.contains('hidden')&&event.data?.type==='xiaolin_fay_updated')syncFayFromBackend();
});

$('#vad-silence-range').oninput=e=>updateVadSliderUI(e.target.value==='350'&&$('#vad-silence-val').textContent.startsWith('400 ')?300:e.target.value);
for(const btn of document.querySelectorAll('[data-vad-ms]'))btn.onclick=()=>updateVadSliderUI(btn.dataset.vadMs);
bindWakePresetButtons();
if($('#wake-word-input'))$('#wake-word-input').oninput=e=>{
  const val=e.target.value;
  for(const b of document.querySelectorAll('[data-wake-preset]'))b.classList.toggle('active',b.dataset.wakePreset===val.trim());
  if($('#wake-word-badge'))$('#wake-word-badge').textContent=primaryWakeWord(val);
};
if($('#listen-db-range'))$('#listen-db-range').oninput=()=>updateDbThresholdUI($('#listen-db-range').value,$('#barge-db-range').value);
if($('#barge-db-range'))$('#barge-db-range').oninput=()=>updateDbThresholdUI($('#listen-db-range').value,$('#barge-db-range').value);

async function saveVoicePatch(payload,okMessage){
  $('#save-voice-settings').disabled=true;$('#reset-voice-defaults').disabled=true;
  $('#voice-settings-message').textContent='正在热更新语音断点配置…';
  const active=conversationOwner(false);
  try{
    const prevAgc=Boolean(demo.settings?.mic_agc_enabled);
    const result=await api('/api/settings',{method:'PATCH',body:JSON.stringify(payload)});
    if(!active())return;
    applySettings(result);
    const agcChanged=prevAgc!==Boolean(result.mic_agc_enabled);
    $('#voice-settings-message').textContent=okMessage+(agcChanged&&demo.mic?'（自动增益变更将在下次重开语音时应用）':'');
  }catch(reason){if(active())$('#voice-settings-message').textContent=reason.message;}
  finally{if(active()){$('#save-voice-settings').disabled=false;$('#reset-voice-defaults').disabled=false;}}
}
$('#save-voice-settings').onclick=()=>saveVoicePatch({
  wake_word:($('#wake-word-input')?.value||'').trim(),
  vad_silence_ms:Number($('#vad-silence-range').value),
  vad_threshold:Number($('#vad-threshold-choice').value),
  barge_in_enabled:Boolean($('#barge_in_enabled').checked),
  wake_silence_ms:Number($('#wake-silence-choice').value),
  idle_timeout_seconds:Number($('#idle-timeout-choice').value),
  listen_db_threshold:Number($('#listen-db-range').value),
  barge_in_db_threshold:Number($('#barge-db-range').value),
  mic_agc_enabled:Boolean($('#mic_agc_enabled').checked),
},'已实时生效（视频与当前唤醒不断流）');
$('#reset-voice-defaults').onclick=()=>saveVoicePatch({
  wake_word:(demo.activeAvatarInfo?.default_wake_word||'小霖小霖'),vad_silence_ms:600,vad_threshold:0.65,barge_in_enabled:false,wake_silence_ms:900,idle_timeout_seconds:30,
  listen_db_threshold:-40,barge_in_db_threshold:-24,mic_agc_enabled:false,
},'已恢复并应用默认推荐语音配置');

$('#reload-settings').onclick=async()=>{
  const active=conversationOwner(false);
  try{
    const value=await api('/api/settings');
    if(active())applySettings(value);
  }catch(reason){if(active())$('#settings-message').textContent=reason.message;}
};
$('#sync-fay-now').onclick=async()=>{
  const active=conversationOwner(false);
  const s=await syncFayFromBackend();
  if(!active())return;
  $('#settings-message').textContent=s?('已同步 Fay 人设（'+s.persona_name+'）与 '+s.mcp_tool_count+' 个在线 MCP 工具'):'同步失败，请检查 Fay 后台';
};
$('#model-choice').onchange=modelNote;
$('#dialogue-mode-choice').onchange=modelNote;
$('#save-model-settings').onclick=async()=>{
  $('#save-model-settings').disabled=true;
  $('#settings-message').textContent='正在保存并应用模型与能力配置…';
  const active=conversationOwner(false);
  try{
    const value={avatar_id:($('#avatar-choice')?.value||demo.avatarId||'xiaolin'),dialogue_mode:$('#dialogue-mode-choice').value,model:$('#model-choice').value,lipsync_backend:$('#lipsync-choice').value};
    for(const name of flagNames)value[name]=$('#'+name).checked;
    const result=await api('/api/settings',{method:'PATCH',body:JSON.stringify(value)});
    if(!active())return;
    applySettings(result);
    $('#settings-message').textContent='已保存 · '+(result.dialogue_mode==='fay_agent'?'Fay':modelLabel(result.model))+'，下一轮使用新配置';
  }catch(reason){if(active())$('#settings-message').textContent=reason.message;}
  finally{if(active()){$('#save-model-settings').disabled=false;}}
};
$('#refresh-capabilities').onclick=()=>refreshCapabilities().catch(reason=>$('#knowledge-message').textContent=reason.message);
$('#add-knowledge').onclick=async()=>{
  if(knowledgeSaving||!demo.capabilities||demo.capabilities.knowledge_release)return;
  knowledgeSaving=true;setKnowledgeAccess(false);
  $('#knowledge-message').textContent='正在生成向量并入库…';
  const active=conversationOwner(false);
  try{
    const result=await api('/api/knowledge',{method:'POST',body:JSON.stringify({title:$('#knowledge-title').value,content:$('#knowledge-content').value})});
    if(!active())return;
    $('#knowledge-message').textContent='已入库 '+result.ids.length+' 个片段';$('#knowledge-content').value='';
    await refreshCapabilities();
  }catch(reason){if(active())$('#knowledge-message').textContent=reason.message;}
  finally{
    if(active()){
      knowledgeSaving=false;
      setKnowledgeAccess(!!demo.capabilities&&!demo.capabilities.knowledge_release);
    }
  }
};
controlConnect();
document.querySelector('#boot-retry')?.remove();
