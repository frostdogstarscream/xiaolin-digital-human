'use strict';
// Load a local, generated test pattern only. Intercept even the navigation
// request in a fresh offline context. This does not start a WebRTC session.
async function check(browser, source) {
  const fs = require('node:fs');
  const crypto = require('node:crypto');
  const bytes=fs.readFileSync(source);
  const hash=crypto.createHash('sha256').update(bytes).digest('hex');
  const page=await browser.newPage({offline:true});
  const details={browser:browser.version(),sha256:hash};
  try {
    await page.route('**/*',r=>r.fulfill({contentType:'text/html',body:'<!DOCTYPE html><title>Decoder</title>'}));
    await page.goto('https://127.0.0.1/');
    let timer;
    try {
      const values=await Promise.race([page.evaluate(decode,JSON.parse(bytes)),new Promise((_,reject)=>{
        timer=setTimeout(()=>reject(Error('Decoder check exceeded 40 seconds')),40000);
      })]);
      return {...details,...values};
    } finally { clearTimeout(timer); }
  } finally {
    await page.close();
  }
}

async function decode({codec,frames,width,height,fps}) {
  if (!isSecureContext || !/^avc1\.4d[0-9a-f]{2}2a$/.test(codec) ||
      frames.length!==250 || width!==1080 || height!==1920 || fps!==50) throw Error('Unexpected fixture');
  const config={codec,codedWidth:width,codedHeight:height,optimizeForLatency:true};
  const supports=await VideoDecoder.isConfigSupported(config);
  const hardware=await VideoDecoder.isConfigSupported({...config,hardwareAcceleration:'prefer-hardware'});
  if (!supports.supported) throw Error('Unsupported decoder');
  const chunks=frames.map(({key,chunk},i)=>new EncodedVideoChunk({
    type:key?'key':'delta',timestamp:i*20_000,duration:20_000,
    data:Uint8Array.from(atob(chunk), c=>c.charCodeAt(0))
  }));
  const rounds=[];
  for (const mode of ['capacity','realtime','realtime']) {
    const issued=[],latency=[];
    let peak=0,wrong=0,late=0,maxSlip=0,failed=false,last;
    const decoder=new VideoDecoder({
      output(frame){
        try {
          last=performance.now();
          const i=latency.length;
          if (frame.timestamp!==i*20_000 || frame.displayWidth!==width || frame.displayHeight!==height ||
              !Number.isFinite(issued[i])) wrong++;
          latency.push(last-issued[i]);
        }finally{frame.close();}
      },
      error(){failed=true;}
    });
    try {
      decoder.configure(config);
      const t=performance.now();
      for (let i=0;i<chunks.length;i++){
        if (mode==='realtime') {
          const left=t+20*i-performance.now();
          if(left>0)await new Promise(done=>setTimeout(done,left));
          const slip=performance.now()-(t+20*i);
          if (slip>20) late++;
          maxSlip=Math.max(maxSlip,slip);
        } else if(decoder.decodeQueueSize>=8) {
          await new Promise(done=>decoder.addEventListener('dequeue',done,{once:true}));
        }
        issued.push(performance.now());
        decoder.decode(chunks[i]);
        peak=Math.max(peak,decoder.decodeQueueSize);
      }
      await decoder.flush();
      if(failed || latency.length!==chunks.length) throw Error('Incomplete decoding');
      const sorted=latency.sort((a,b)=>a-b);
      const ms=x=>Math.round(x*100)/100;
      rounds.push({mode,frames:latency.length,wrong,peak,late,maxSlipMs:ms(maxSlip),elapsedMs:ms(last-t),
        medianMs:ms(sorted[124]),p95Ms:ms(sorted[237]),maxMs:ms(sorted.at(-1))});
    } finally {
      if (decoder.state!=='closed') decoder.close();
    }
  }
  return {codec,width,height,fps,hardwarePreferred:hardware.supported,rounds};
}

function eligible(result, hash) {
  return typeof hash==='string' && /^[a-f0-9]{64}$/.test(hash) && result?.sha256===hash && result?.width===1080 && result.height===1920 && result.fps===50 &&
    /^avc1\.4d[0-9a-f]{2}2a$/.test(result.codec) && result.rounds?.length===3 &&
    Array.isArray(result.rounds) && result.rounds.every((r,i)=>r?.frames===250 && r.wrong===0 && r.elapsedMs>0 && Number.isFinite(r.elapsedMs) &&
      (i===0 ? r.mode==='capacity' && r.elapsedMs<=5000 :
        r.mode==='realtime' && r.elapsedMs>=4960 && r.elapsedMs<=5100 &&
        Number.isFinite(r.p95Ms) && r.p95Ms>=0 && r.p95Ms<=20 &&
        Number.isFinite(r.maxMs) && r.maxMs>=r.p95Ms && r.maxMs<=100 &&
        Number.isInteger(r.late) && r.late>=0 && r.late<=2));
}
module.exports={check,decode,eligible};
