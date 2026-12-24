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

function captureEnvironment(){
  const vm=require('node:vm');
  const fs=require('node:fs');
  const env={
    document:new EventTarget(),navigator:{userAgent:'test'},performance,
    setInterval:(fn,ms)=>{assert.equal(ms,5000);env.poll=fn;return 17;},
    clearInterval:id=>{assert.equal(id,17);env.poll=null;}
  };
  vm.runInNewContext(fs.readFileSync(require.resolve('./capture_session.js'),'utf8'),env);
  return env;
}

test('suspended capture resumes once per outstanding request and releases every listener',async()=>{
  const env=captureEnvironment(), c=new env.AvatarCaptureSession(), d=device();
  await c.start(d.options);
  const mic=c.current, context=mic.context=new EventTarget();
  mic.worklet={port:{}};
  const wait=deferred();
  let attempts=0, listening=true;
  context.state='running';
  context.resume=()=>{attempts++;return wait.promise;};
  context.close=async()=>{};
  c.listen(mic,{listening:()=>listening});
  context.state='suspended';
  context.dispatchEvent(new Event('statechange'));
  env.document.dispatchEvent(new Event('visibilitychange'));
  env.poll();
  assert.equal(attempts,1);
  wait.resolve();
  await new Promise(resolve=>setImmediate(resolve));
  listening=false;env.poll();
  assert.equal(attempts,1);
  listening=true;context.state='interrupted';env.poll();
  assert.equal(attempts,2);
  const late=env.poll;
  c.stop();
  assert.equal(env.poll,null);
  await new Promise(resolve=>setImmediate(resolve));
  env.document.dispatchEvent(new Event('visibilitychange'));
  context.dispatchEvent(new Event('statechange'));
  late();
  assert.equal(attempts,2);
  assert.equal(d.track.stops,1);
});

test('one worklet packet goes to one live socket, paused and stale owners never upload',async()=>{
  const env=captureEnvironment(), c=new env.AvatarCaptureSession(), d=device();
  await c.start(d.options);
  const mic=c.current;
  mic.context=new EventTarget();
  mic.context.state='running';
  mic.worklet={port:{}};
  const sent=[],times=[];
  let ready=false;
  const options={listening:()=>true,ready:()=>ready,floor:()=>-40,
    volume:()=>{},latency:{input:(...args)=>times.push(args)},send:b=>sent.push(b)};
  c.listen(mic,options);
  const stale=mic.worklet.port.onmessage;
  const event={data:{pcm:new ArrayBuffer(640),db:-22,at:100}};
  stale(event);
  ready=true;
  c.listen(mic,options);
  stale(event);
  assert.equal(sent.length,0);
  const current=mic.worklet.port.onmessage;
  current(event);
  assert.equal(sent[0],event.data.pcm);
  assert.deepEqual(times[0].slice(0,3),[-22,100,-40]);
  for(let i=0;i<300;i++)current(event);
  assert.equal(mic.intervals.length,250);
  c.stop();
  current(event);
  assert.equal(times.length,301);
  assert.equal(sent.length,301);
});
