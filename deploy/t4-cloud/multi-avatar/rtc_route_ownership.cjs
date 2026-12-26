'use strict';
// Synthetic loopback only. Keep the real receiver active. Evaluate the decision
// to promote, without invoking any remote TURN service or closing the connection.
function handlers(demo, transport) {
  const section=(a,b)=>{
    const i=demo.indexOf(a),j=demo.indexOf(b,i+a.length);
    if(i<0||j<=i)throw Error('missing route handler');
    return demo.slice(i,j);
  };
  return `(()=>{
    const $=()=>null, clearWorkbench=()=>{}, renderHoloSamples=()=>{}, updateControls=()=>{};
    const latency={reset:()=>{},history:[]};
    let captionTrack=null,subtitleNodes=null,conversationGeneration=0;
    ${transport}
    const controller=window.AvatarTransport.routeController;
    return pc=>{
      const demo={pc,checkRoute:()=>{},events:[],rows:new Map(),voiceRows:[]};
      const smartRoute=controller();
      // Give the real handlers the same lexical context as the page.
      ${section('function applyAvatarState(', 'async function switchAvatar(')}
      ${section('function clearConversation(', 'function releaseMedia(')}
      const role=id=>applyAvatarState(id,[{id:'left'},{id:'right'}]);
      return {role,route:smartRoute};
    };
  })()`;
}
async function probe({pc,video},wait,delay,clean,scenario) {
  const config={iceServers:[{urls:['stun:127.0.0.1:31200','turn:127.0.0.1:31201?transport=udp',
    'turn:127.0.0.1:31202?transport=tcp']}]};
  const presented=()=>video.getVideoPlaybackQuality().totalVideoFrames;
  const first=presented();
  const pair=[];
  for(const factory of [window.previous,window.candidate]) {
    const {route,role}=factory(pc);
    route.choose(config,1,false,null);
    route.choose(config,2,false,null);
    if(route.tier!==2)throw Error('fixture route');
    route.attach(pc,performance.now());
    role('left');
    const votes=[], relays=[];
    const start=performance.now();
    let round=0;
    const canProbe=()=>pc.connectionState==='connected'&&video.videoWidth===160;
    const direct=scenario!=='relay';
    const request=(probe,relay)=>route.check(pc,start+31000*(++round),canProbe,probe,
      tier=>votes.push({round,tier}),relay);
    const normal=()=>request(async()=>direct,async()=>true);
    const change=()=>{role('right');role('left');};
    await normal();
    if(scenario==='same'||scenario==='between') {
      if(scenario==='same')role('left');else change();
      await normal();
    }else {
      let finish;
      async function hold(){
        const stats=await pc.getStats();
        if(![...stats.values()].some(r=>r.type==='inbound-rtp'&&r.framesDecoded>0))
          throw Error('media evidence');
        return new Promise(resolve=>{finish=resolve;});
      }
      const job=request(direct?hold:async()=>false,async()=>{
        if(!direct)return hold();
        relays.push(round);return true;
      });
      await wait(()=>!!finish,2000);
      change();
      finish(scenario!=='negative');
      await job;
    }
    await normal();await normal();
    pair.push({votes,relays});
  }
  await wait(()=>presented()>first);
  if(pc.connectionState!=='connected')throw Error('disconnected');
  return {pair,advanced:presented()-first};
}

const scenarios=['same','between','direct','relay','negative'];
async function compare(browser, sources, loopback) {
  const page=await browser.newPage();
  try {
    const issues=[];
    page.on('pageerror',err=>issues.push(err.name));
    await page.route('**/*',route=>{issues.push('request');return route.abort();});
    for(const name of ['previous','candidate']){
      await page.addScriptTag({content:'window.'+name+'='+handlers(sources[name].demo,sources[name].transport)});
    }
    await page.addScriptTag({content:'window.ownerProbe='+probe.toString()});
    const records=[];
    for(const scenario of scenarios) {
      records.push({scenario,...await page.evaluate(loopback,{scenario})});
    }
    return {version:browser.version(),records,issues};
  } finally {await page.close();}
}

function verify(result) {
  if(result.issues.length || result.records.length!==scenarios.length)throw Error('page');
  for(const [i,row] of result.records.entries()) {
    const s=scenarios[i], tier=Number(s==='relay');
    const expected=[
      {votes:[{round:s==='negative'?4:2,tier}],relays:s==='negative'?[2]:[]},
      {votes:[{round:s==='same'?2:s==='between'?3:4,tier}],relays:[]}
    ];
    if(row.scenario!==s || !(row.advanced>0) || JSON.stringify(row.pair)!==JSON.stringify(expected))
      throw Error('mismatch: '+s);
  }
}

module.exports={compare,verify};
if(require.main===module)(async()=>{
  const fs=require('node:fs'),path=require('node:path'),{chromium}=require('playwright');
  if(process.argv.length!==3)throw Error('use a local copy of the previous gateway scripts');
  const sources={};
  for(const [key,root]of [['previous',process.argv[2]],['candidate',
      path.resolve(__dirname,'../../../avatar-2d/experiments/qwen-realtime-v2')]]){
    sources[key]={demo:fs.readFileSync(path.join(root,'demo.js'),'utf8'),
                   transport:fs.readFileSync(path.join(root,'rtc_transport.js'),'utf8')};
  }
  const browser=await chromium.launch({channel:'msedge',headless:true,
    args:['--disable-background-networking','--no-first-run','--mute-audio']});
  try{
    const result=await compare(browser,sources,require('./rtc_poll_ownership.cjs').exercise);
    console.log(JSON.stringify(result));
    verify(result);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
