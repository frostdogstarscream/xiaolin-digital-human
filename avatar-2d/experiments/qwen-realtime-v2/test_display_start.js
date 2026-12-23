const assert=require('node:assert/strict');
const test=require('node:test');
const path=require('node:path'),fs=require('node:fs'),vm=require('node:vm');

const src=fs.readFileSync(path.join(__dirname,'demo.js'),'utf8');
const boot=src.slice(0,src.indexOf('const stage='));
function preferences(win){
  const document={documentElement:{dataset:{presenter:'peizong'}}};
  return vm.runInNewContext(boot+';({demo,savePreference})',{window:win,document});
}

test('denied browser storage keeps Peizong visible and requires a tap before capture',()=>{
  const win={get localStorage(){throw Error('blocked');}};
  const {demo,savePreference}=preferences(win);
  assert.equal(demo.wantMic,false);
  assert.equal(demo.avatarId,'peizong');
  assert.equal(demo.subtitleMode,'auto');
  assert.doesNotThrow(()=>savePreference('xiaolin_auto_mic','1'));
});
test('quota failure cannot abort microphone shutdown or overwrite a saved preference',()=>{
  const data={xiaolin_auto_mic:'0',xiaolin_subtitle_mode:'off'};
  const {demo,savePreference}=preferences({localStorage:{
    getItem:key=>data[key]??null,setItem(){throw Error('quota');}
  }});
  assert.equal(demo.wantMic,false);
  assert.equal(demo.subtitleMode,'off');
  assert.doesNotThrow(()=>savePreference('xiaolin_auto_mic','1'));
  assert.equal(data.xiaolin_auto_mic,'0');
});
test('readable browser storage retains the existing first-visit defaults and opt-out',()=>{
  const data={};
  const win={localStorage:{getItem:key=>data[key]??null,setItem:(key,value)=>{data[key]=value;}}};
  const {demo,savePreference}=preferences(win);
  assert.equal(demo.wantMic,true);
  savePreference('xiaolin_auto_mic','0');
  assert.equal(preferences(win).demo.wantMic,false);
});
