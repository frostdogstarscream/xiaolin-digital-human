// Uses the local Playwright installation, synthetic inputs only.
const {chromium}=require('playwright'), fs=require('fs'),path=require('path');
const tag=process.argv[2]||'run';
const dir=path.resolve('output/playwright/edge-patch',tag);
fs.mkdirSync(dir,{recursive:true});
(async()=>{
 const browser=await chromium.launch({channel:'chrome',headless:true,args:['--mute-audio','--autoplay-policy=no-user-gesture-required']});
 try{
 const page=await browser.newPage({viewport:{width:1150,height:900}});
 const errors=[];
 page.on('pageerror',e=>errors.push(e.message));
 page.on('console',m=>{if(m.type()==='error')console.log(m.text().slice(0,120))});
 await page.addInitScript(()=>{
   const Native=window.WebSocket;
   window.WebSocket=class extends Native{
     set onmessage(fn){
       let held=null;
       function pause(ms){
         held=[];
         setTimeout(()=>{const queue=held;held=null;for(const msg of queue)fn(msg)},ms)
       }
       super.onmessage=e=>{
         if(e.data instanceof ArrayBuffer){
           const seq=new DataView(e.data).getUint32(0,true);
           if(seq===50 && window.testMode==='drop'){this.close();return}
           if(seq===50 && window.testMode==='jitter')pause(700);
           if(seq===50 && window.testMode==='small')pause(120);
         }
         if(held)held.push(e);
         else fn(e);
       }
     }
   };
 });
 if(tag.startsWith('file')){
   await page.context().setOffline(true);
   await page.goto(require('url').pathToFileURL(path.resolve('output/edge-patch-lab/offline/index.html')).href);
 }else await page.goto('http://127.0.0.1:18780/');
 await page.waitForFunction(()=>!document.getElementById('replay').disabled,null,{timeout:50000});
 await page.waitForTimeout(1800);
 const idle=await page.locator('#fps').innerText();
 console.log('idle',idle);
 for(const arg of process.argv.slice(3)){
  const [mode,q]=arg.split('-');
  const r=await page.evaluate(()=>edgeLab.results.length);
  await page.selectOption('#question',q);
  await page.evaluate(m=>window.testMode=m,mode);
  if(mode==='offline')await page.context().setOffline(true);
  await page.locator(['online','cut','jitter','drop','small'].includes(mode)?'#online':'#replay').click();
  if(mode==='cut'){
    await page.waitForFunction(()=>document.getElementById('seq').innerText!=='—');
    await page.waitForTimeout(330);
    await page.locator('#stop').click();
  }
  if(mode==='shot'){
    await page.waitForFunction(()=>document.getElementById('seq').innerText!=='—');
    await page.waitForTimeout(440);
    await page.screenshot({path:path.join(dir,'player.png')});
  }
  await page.waitForFunction(n=>edgeLab.results.length>n,r,{timeout:52000});
  const rows=await page.evaluate(()=>edgeLab.results);
  console.log(JSON.stringify([mode,rows.at(-1)]));
  rows.at(-1).scenario=mode;
  await page.evaluate(m=>edgeLab.results.at(-1).scenario=m,mode);
  if(mode==='offline')await page.context().setOffline(false);
  fs.writeFileSync(path.join(dir,'test.json'),JSON.stringify({idle,errors,rows},null,2));
  if(rows.at(-1).reason!==(mode==='cut'?'已停止':mode==='drop'?'隔离服务未连接，可本地回放':'播放完成'))throw Error(rows.at(-1).reason);
  await page.waitForTimeout(mode==='cut'?750:400);
 }
 if(errors.length)throw Error(errors.join(','));
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})


