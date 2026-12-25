'use strict';

const crypto = require('node:crypto');
const fs = require('node:fs');
const {observeDisplay} = require('./rtc_display_probe.cjs');

async function trial(browser, source, kind, blocked) {
  const hash = crypto.createHash('sha256').update(source).digest('hex');
  if (hash !== 'a307863b3e361d1cfcdfbe5ef378806c682cd3db922fb8b295a20c084a027c05' ||
      !['file','stream'].includes(kind)) throw Error('Expected the B4.17 remux');
  const page = await browser.newPage({offline:true,viewport:{width:1080,height:1920}});
  try {
    const body = '<!doctype html><style>body{margin:0}</style>' +
      (kind==='stream' ? '<video id="feed" hidden muted preload="auto" playsinline></video>' : '') +
      '<video id="avatar" muted preload="auto" playsinline></video>';
    await page.route('**/*', r=>r.request().url()==='https://127.0.0.1/'?
        r.fulfill({contentType:'text/html',body}):r.abort());
    await page.addInitScript(observeDisplay);
    await page.goto('https://127.0.0.1/');
    const report = await page.evaluate(async ({bytes,blocked})=>{
      const feed = document.getElementById('feed');
      const avatar = document.getElementById('avatar');
      const src = feed || avatar;
      const url = URL.createObjectURL(new Blob([Uint8Array.from(atob(bytes), c=>c.charCodeAt(0))],
        {type:'video/mp4'}));
      const stalls = [], timers = [];
      let track;
      const quality = v=>{
        const q = v.getVideoPlaybackQuality();
        return [q.totalVideoFrames, q.droppedVideoFrames];
      };
      try {
        const timeout = new Promise((resolve,reject)=>{
          timers.push(setTimeout(()=>reject(Error('Test card timeout')),15000));
        });
        const done = new Promise((resolve,reject)=>{
          src.onended = resolve;
          src.onerror = ()=>reject(Error('Card decode failed'));
        });
        const ready = new Promise(resolve=>{src.oncanplay = resolve;});
        src.src = url;
        await Promise.race([ready,done,timeout]);
        if (feed) {
          track = feed.captureStream();
          avatar.srcObject = track;
        }
        const plays = [src.play()];
        if (feed) plays.push(avatar.play());
        await Promise.race([Promise.all(plays),timeout]);
        // Only the offline test card receives a bounded main-thread delay.
        if (blocked) for (const delay of [650,1650,2650,3650]) timers.push(setTimeout(()=>{
          const start=performance.now();
          while(performance.now()-start<85) {}
          stalls.push([Math.round(start*1000), Math.round(performance.now()*1000)]);
        },delay));
        await Promise.race([done,timeout]);
        await new Promise(resolve=>setTimeout(resolve,150));
        return {source:quality(src),target:quality(avatar),stalls,span:Math.round(src.duration*1000),
          width:src.videoWidth,height:src.videoHeight,trace:window.readTrialDisplay()};
      } finally {
        for(const t of timers)clearTimeout(t);
        for(const sender of track?.getTracks()||[])sender.stop();
        URL.revokeObjectURL(url);
      }
    }, {bytes:source.toString('base64'),blocked});
    return {browser:browser.version(), hash, kind, blocked, ...report};
  } finally { await page.close(); }
}

module.exports={trial};

if(require.main===module){
  const {chromium}=require('playwright');
  (async()=>{
    const source=fs.readFileSync(process.argv[2]);
    const browser=await chromium.launch({channel:'msedge',headless:true,
      args:['--disable-background-networking','--no-first-run','--mute-audio']});
    try {
      for (const kind of ['file','stream']) {
        for (const [i,blocked] of [false,true,true,false].entries()) {
          const r = await trial(browser,source,kind,blocked);
          const label = kind+'-'+(i+1);
          fs.writeFileSync(process.argv[3]+'/'+label+'.json',JSON.stringify(r),{flag:'wx'});
          console.log(label,r.width,r.height,r.span,r.source,r.target,r.stalls.length,
            r.trace.frames.length,r.trace.refresh.length,r.trace.errors,r.trace.hidden);
        }
      }
    } finally {await browser.close();}
  })().catch(e=>{console.error(e.message.slice(0,200));process.exitCode=1;});
}
