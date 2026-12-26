'use strict';
// Run actual page handlers with two invented roles and controllable completion order.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'demo.js'),'utf8');
function section(from,to){
  const start=source.indexOf(from),end=source.indexOf(to,start+from.length);
  assert(start>=0&&end>start,from);
  return source.slice(start,end);
}
const code=[
  section('// Browser policy','const capture=new'),
  section('function applyAvatarState(','async function switchAvatar('),
  section('let reconnectTimer=','function row(role'),
  section('async function sound(','function seedVoice('),
  section('async function activateHoloSession(', 'async function connectRtc('),
  section('async function askViaStage(',"$('#question').onsubmit"),
].join('\n');
function setup(AvatarPerformance){
  const sent=[],rows=[],mics=[],elements=new Map();
  let finish;
  const play=new Promise(resolve=>{finish=resolve;});
  const empty=()=>{};
  const document={documentElement:{dataset:{presenter:'amber'}},querySelectorAll:()=>[],
    querySelector(id){
      if(!elements.has(id))elements.set(id,{style:{},classList:{add:empty,remove:empty,toggle:empty,contains:()=>true},
        textContent:'',options:[],replaceChildren(){this.textContent='';},value:'',play(){return play;}});
      return elements.get(id);
    }};
  const get=id=>document.querySelector('#'+id);
  const socket=()=>({readyState:1,send:s=>sent.push(JSON.parse(s)),close:empty});
  const context=vm.createContext({AvatarPerformance,document,URLSearchParams,WebSocket:{OPEN:1},location:{search:''},clearTimeout,setTimeout,
    latency:{reset:empty,history:[]},taskWrap:null,stopCaption:empty,stopMic:empty,updateControls:empty,
    primaryWakeWord:empty,bindWakePresetButtons:empty,renderHoloSamples:empty,seedVoice:()=>false,
    row:(role,q)=>rows.push(q),startMic:async()=>{mics.push(1);},cancelAnimationFrame:empty,
    captionTrack:{shown:'old'},subtitleNodes:{},syncHoloGuide:empty,clearWorkbench:empty,updateErrorBadge:empty});
  context.window=context;
  vm.runInContext(fs.readFileSync(path.join(__dirname,'rtc_transport.js'),'utf8'),context);
  vm.runInContext(code,context);
  const demo=context.qwenDemo;
  function connect(){
    Object.assign(demo,{ws:socket(),pc:{connectionState:'connected',close:empty},session:'same',ready:true});
    get('avatar').muted=true;
  }
  connect();
  return {context,demo,get,connect,sent,rows,mics,finish};
}

test('the current owner sends exactly one text request after sound is unlocked',async()=>{
  const b=setup();
  const ticket=b.context.askViaStage('hello');
  b.finish();await ticket;
  assert.deepEqual(b.sent,[{type:'text',text:'hello'}]);
  assert.deepEqual(b.rows,['hello']);
});
test('an old text request never reaches a new socket even with a reused session label',async()=>{
  const b=setup();
  const ticket=b.context.askViaStage('old');
  b.context.releaseMedia();b.connect();
  b.finish();await ticket;
  assert.deepEqual(b.sent,[]);
  assert.deepEqual(b.rows,[]);
  assert.equal(b.demo.thinking,false);
  assert.equal(b.demo.soundUnlocked,false);
});
test('switching role and back cancels pending sends without replacing the peer',async()=>{
  const b=setup();
  const ticket=b.context.askViaStage('old');
  b.context.applyAvatarState('blue',[{id:'blue',name:'Blue'}]);
  b.context.applyAvatarState('amber',[{id:'amber',name:'Amber'}]);
  b.finish();await ticket;
  assert.deepEqual(b.sent,[]);
  assert.deepEqual(b.rows,[]);
});
test('the page binds media statistics to the same conversation generation as pending sends',()=>{
  let capture;
  const b=setup({watch(demo,video,label,reconnect,owner){capture=owner;}});
  const previous=capture();
  const peer=b.demo.pc;
  b.context.applyAvatarState('amber',[{id:'amber',name:'Amber'}]);
  assert.equal(previous(),true);
  b.context.applyAvatarState('blue',[{id:'blue',name:'Blue'}]);
  b.context.applyAvatarState('amber',[{id:'amber',name:'Amber'}]);
  assert.equal(peer,b.demo.pc);
  assert.equal(previous(),false);
  assert.equal(capture()(),true);
});

test('a metadata refresh for the same role preserves the pending turn',async()=>{
  const b=setup();
  const ticket=b.context.askViaStage('same');
  b.context.applyAvatarState('amber',[{id:'amber',name:'Amber'}]);
  b.finish();await ticket;
  assert.equal(b.sent.length,1);
});
test('abandoned sound completions cannot open a microphone in another connection',async()=>{
  for(const action of ['activateHoloSession','tryAutoEnterHolo']){
    const b=setup();b.demo.wantMic=true;
    const pending=b.context[action]();
    b.context.releaseMedia();b.connect();
    b.finish();await pending;
    assert.deepEqual(b.mics,[]);
  }
});
test('a new role or connection cannot see prior dialogue, actions or timing history',()=>{
  for(const reconnect of [true,false]){
    const b=setup(),d=b.demo;
    d.rows.set('q',{});d.voiceRows.push('q');d.events.push({text:'old'});
    d.pendingResponseId='r';d.lastCapability={};d.lastResponse={};b.context.latency.history.push({});
    for(const name of ['messages','subtitle-user','subtitle-assistant','metrics'])b.get(name).textContent='old';
    b.get('text').value='old';
    if(reconnect){b.context.releaseMedia();assert.equal(d.session,null);}
    else b.context.applyAvatarState('blue',[{id:'blue',name:'Blue'}]);
    assert.equal(d.rows.size+d.events.length+d.voiceRows.length+b.context.latency.history.length,0);
    for(const name of ['messages','subtitle-user','subtitle-assistant','metrics'])assert.equal(b.get(name).textContent,'');
    assert.equal(b.get('text').value,'');
    assert(!d.lastResponse&&!d.lastCapability&&!d.pendingResponseId);
    assert.equal(b.context.captionTrack,null);
  }
});
