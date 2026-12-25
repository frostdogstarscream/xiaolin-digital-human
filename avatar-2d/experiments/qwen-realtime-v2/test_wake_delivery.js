const {test}=require('node:test');
const assert=require('node:assert/strict');
const {WakeDelivery,TurnLatency}=require('./capture_session.js');

function session(enabled=true){
  const rows=[];
  const latency=new TurnLatency(row=>rows.push(row));
  if(enabled)latency.wakeDelivery=new WakeDelivery();
  return {latency,rows,meter:latency.wakeDelivery};
}

function welcome(l,id='current',t=0){
  l.event({type:'ready'},0,0);
  l.input(-20,20,-30,20);
  l.event({type:'wake_state',state:'checking'},40,40);
  l.event({type:'response_started',response_id:id},t+60,t+60);
  l.event({type:'playing',response_id:id,pcm_to_play_ms:12,
    timing:{source:'welcome',model:'test',avatar_id:'local'}},t+100,t+100);
}

function done(l,t,id='current'){
  l.event({type:'playback_done',response_id:id},t+100,t+100);
}

test('diagnosis can retain sound beyond the original measurement deadline',()=>{
  const {latency:l,meter,rows}=session();
  welcome(l);done(l,735);
  assert.equal(meter.read(1383).pending.firstMs,null);
  l.output(1555,1555);l.output(1565,1565);
  assert.deepEqual(meter.read(1600),{events:[{firstMs:1455,secondMs:1465,doneMs:735,
    firstMinusDoneMs:720,reason:'observed'}],dropped:0,pending:null});
  assert.deepEqual(rows,[]);
});

test('identical input produces identical latency rows with or without the observer',()=>{
  for(const first of [139,740,845,1455]){
    const control=session(false),trial=session(true);
    for(const {latency:l} of [control,trial]){
      welcome(l);
      if(first>=740)done(l,740);
      l.output(100+first,100+first);l.output(110+first,110+first);
      if(first<740)done(l,740);
      assert.equal(l.wakeDelivery?.read(2200).events[0].firstMinusDoneMs??first-740,first-740);
    }
    assert.deepEqual(trial.rows,control.rows);
    assert.equal(control.rows.length,first===1455?0:1);
  }
});

test('ignore pre-notice samples, replays and unrelated completions',()=>{
  const {latency:l,meter}=session();
  welcome(l);l.output(50,110);l.output(NaN,120);
  done(l,25,'foreign');
  l.output(140,142);l.output(140,150);l.output(139,151);
  assert.deepEqual(meter.read(160).pending,{firstMs:42,secondMs:null,doneMs:null});
  l.output(160,170);done(l,100);done(l,200);
  assert.deepEqual(meter.read(400).events,[{firstMs:42,secondMs:70,doneMs:100,
    reason:'observed',firstMinusDoneMs:-58}]);
});

test('an interruption or next response must retire any earlier wake',()=>{
  for(const event of [{type:'interrupted',source:'voice',followup:true},
      {type:'response_started',response_id:'next'},{type:'wake_state',state:'waiting'},
      {type:'speech_started'},{type:'error'}]){
    const {latency:l,meter}=session();
    welcome(l);l.event(event,120,120);l.output(150,150);done(l,160);
    const a=meter.read(600);
    assert.equal(a.pending,null);
    assert.equal(a.events.length,1);
    assert.equal(a.events[0].firstMs,null);
    assert.equal(a.events[0].firstMinusDoneMs,null);
  }
});

test('no persisted identity or stale results across connections, models or avatars',()=>{
  for(const type of ['ready','provider_stopped','avatar_changed']){
    const {latency:l,meter}=session();
    welcome(l,'private-id');l.output(170,170);l.output(180,180);done(l,90,'private-id');
    const a=meter.read(200);
    assert.equal(a.events.length,1);
    assert.doesNotMatch(JSON.stringify(a),/private-id|model|avatar|local/);
    a.events[0].doneMs=-999;
    assert.equal(meter.read(300).events[0].doneMs,90);
    l.event({type},350,350);
    assert.deepEqual(meter.read(400),{events:[],dropped:0,pending:null});
  }
});

test('a normal reply, filler or missing identity cannot become a welcome',()=>{
  for(const props of [{id:'normal',source:'voice'},{id:'f',source:'welcome',filler:true},
      {source:'welcome'},{id:'',source:'welcome'},{id:'n',source:'wake_question'}]){
    const m=new WakeDelivery();
    m.event({type:'response_started',response_id:props.id},0,0);
    m.event({type:'playing',response_id:props.id,timing:props},10,10);
    m.output(20,20);m.output(30,30);
    m.event({type:'playback_done',response_id:props.id},100,100);
    assert.deepEqual(m.read(120),{events:[],dropped:0,pending:null});
  }
});

test('bounded private history, missing clocks and missing sound stay distinct',()=>{
  const m=new WakeDelivery();
  for(let i=0;i<20;i++){
    const t=i*10000,id=String(i);
    m.event({type:'response_started',response_id:id},t,t);
    m.event({type:'playing',response_id:id,timing:{source:'welcome'}},t,t+100);
    m.read(t+(i%2===0?50:10000));
  }
  const r=m.read(300000);
  assert.equal(r.dropped,4);assert.equal(r.events.length,16);
  assert.ok(r.events.every(e=>e.firstMs===null&&e.firstMinusDoneMs===null));
  assert.deepEqual(r.events.slice(-2).map(e=>e.reason),['clock','expired']);
});

test('a failing diagnostic cannot suppress a valid first sound',()=>{
  const control=session(false),broken=session(false);
  broken.latency.wakeDelivery={event(){throw Error('event');},output(){throw Error('audio');}};
  for(const {latency:l} of [control,broken]){
    welcome(l);l.output(160,160);l.output(180,180);done(l,700);
  }
  assert.equal(control.rows.length,1);assert.deepEqual(broken.rows,control.rows);
});
