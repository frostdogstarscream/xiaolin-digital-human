const {test}=require('node:test');
const assert=require('node:assert/strict');
const CaptureSession=require('./capture_session.js');

function deferred(){
  let resolve;
  const promise=new Promise(done=>{resolve=done;});
  return {promise,resolve};
}
function device(){
  const track=new EventTarget();
  track.stops=0;
  track.stop=()=>track.stops++;
  const stream={getTracks:()=>[track],getAudioTracks:()=>[track]};
  let acquired=0,prepared=0,ended=0;
  const options={owner:{},connected:()=>true,acquire:async()=>{acquired++;return stream;},
    prepare:async()=>{prepared++;},ended:()=>{ended++;}};
  return {track,stream,options,counts:()=>[acquired,prepared,ended]};
}
test('two taps and automatic startup share the same permission request',async()=>{
  const c=new CaptureSession(), d=device();
  const a=c.start(d.options);
  assert.equal(a,c.start(d.options));
  await a;
  assert.equal(true,c.current.ready);
  assert.deepEqual(d.counts(),[1,1,0]);
  c.stop();c.stop();
  assert.equal(d.track.stops,1);
});
test('late permission from a discarded peer cannot attach to a new peer',async()=>{
  const c=new CaptureSession(), old=device(), fresh=device(), wait=deferred();
  const a=c.start({...old.options,acquire:()=>wait.promise});
  await c.start(fresh.options);
  wait.resolve(old.stream);
  await a;
  assert.equal(old.track.stops,1);
  assert.equal(old.counts()[1],0);
  assert.equal(fresh.track.stops,0);
  assert.equal(c.current.owner,fresh.options.owner);
  c.stop();
});
test('leaving during Worklet setup closes every node even if a disconnect throws',async()=>{
  const c=new CaptureSession(), d=device(), wait=deferred(), armed=deferred();
  let disposed=0;
  const worklet={port:{onmessage:()=>{}},disconnect(){throw Error('already closed');}};
  const a=c.start({...d.options,prepare:async mic=>{
    mic.worklet=worklet;
    mic.stopClock=()=>disposed++;
    mic.source={disconnect:()=>disposed++};
    mic.context={close:async()=>{disposed++;}};
    armed.resolve();await wait.promise;
    throw Error('stale request');
  }});
  await armed.promise;
  c.stop();wait.resolve();await a;
  assert.equal(worklet.port.onmessage,null);
  assert.equal(disposed,3);
  assert.equal(d.track.stops,1);
  assert.equal(c.current,null);
});
test('only the matching listening acknowledgement can open the mic',async()=>{
  const c=new CaptureSession(), d=device();
  const first=deferred(),second=deferred();
  const a=c.start({...d.options,prepare:mic=>c.waitForReady(mic,first.resolve)});
  const stale=await first.promise;
  c.stop();await a;
  const b=c.start({...device().options,prepare:mic=>c.waitForReady(mic,second.resolve)});
  const id=await second.promise;
  assert.equal(c.acknowledge(stale),false);
  assert.equal(c.acknowledge(id),true);
  assert.equal(c.acknowledge(id),false);
  await b;c.stop();
});
test('an absent acknowledgement frees a pending device and permits retry',async()=>{
  const c=new CaptureSession(), d=device();
  await assert.rejects(c.start({...d.options,prepare:mic=>c.waitForReady(mic,()=>{},10)}),/超时/);
  assert.equal(d.track.stops,1);
  assert.equal(c.current,null);
  await c.start(device().options);
  assert.equal(c.current.ready,true);
  c.stop();
});
test('device removal is reported once and an old track cannot stop a new one',async()=>{
  const c=new CaptureSession(), d=device(), fresh=device();
  await c.start(d.options);
  d.track.dispatchEvent(new Event('ended'));
  assert.equal(c.current,null);
  await c.start(fresh.options);
  d.track.dispatchEvent(new Event('ended'));
  assert.equal(c.current.owner,fresh.options.owner);
  assert.deepEqual(d.counts(),[1,1,1]);
  c.stop();
});
test('an already unplugged device cannot enter listening mode',async()=>{
  const c=new CaptureSession(), d=device();
  d.track.readyState='ended';
  await assert.rejects(c.start(d.options),/麦克风/);
  assert.deepEqual(d.counts(),[1,0,0]);
  assert.equal(d.track.stops,1);
});
