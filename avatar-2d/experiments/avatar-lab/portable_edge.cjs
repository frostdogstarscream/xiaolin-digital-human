'use strict';
// Offline browser check for the packaged fictional studio when Python Playwright
// isn't installed. The private handoff stays in anonymous pipes, never in argv.
const assert=require('node:assert/strict');

function target(raw){
  const url=new URL(raw);
  if(url.protocol!=='http:'||url.hostname!=='127.0.0.1'||Number(url.port)<1024||
     !/^#[A-Za-z0-9_-]{43}$/.test(url.hash)||raw!==url.origin+'/'+url.hash)throw Error('handoff');
  return url.origin;
}
function latch(){
  let done;
  const promise=new Promise(resolve=>{done=resolve;});
  return {promise,done};
}
async function bounded(promise){
  let timer;
  try{
    return await Promise.race([promise,new Promise((_,reject)=>{
      timer=setTimeout(()=>reject(Error('deadline')),8500);
    })]);
  }finally{clearTimeout(timer);}
}

async function run(raw,result){
  const origin=target(raw);
  const {chromium}=require('playwright');
  const browser=await chromium.launch({channel:'msedge',headless:true,args:[
    '--no-first-run','--disable-background-networking','--mute-audio','--no-proxy-server']});
  const held=[],waiting=[];
  const text=async(p,q,t)=>p.locator(q).filter({hasText:t}).first().waitFor();
  const click=(p,q)=>p.click(q);
  const ask=p=>click(p,'[data-ask="0"]');
  const apply=async(p,q)=>{await click(p,q);await click(p,'#dialogAction');};
  async function context(){
    const ctx=await browser.newContext({viewport:{width:1300,height:880},serviceWorkers:'block'});
    ctx.setDefaultTimeout(6700);
    await ctx.route('**/*',route=>{
      if(!route.request().url().startsWith(origin+'/')){
        result.external++;return route.abort();
      }
      result.requests++;return route.continue();
    });
    ctx.on('response',r=>{if(r.status()>=400)result.http_errors++;});
    ctx.on('page',p=>{
      result.windows++;
      p.on('pageerror',()=>result.errors++);
      p.on('websocket',ws=>{
        result.watch++;
        if(ws.url()!==origin.replace('http:','ws:')+'/watch')result.external++;
      });
    });
    return ctx;
  }
  async function open(ctx,channel=true){
    const p=await ctx.newPage();
    if(!channel)await p.addInitScript('window.BroadcastChannel=undefined');
    await p.goto(raw);
    await p.waitForSelector('#question');
    assert(await p.evaluate(()=>!location.search&&!location.hash));
    return p;
  }
  async function delay(p,method){
    const arrived=latch(),release=latch(),done=latch();
    held.push(release);waiting.push(done);
    await p.evaluate(()=>{
      window.staleSeen=false;
      const old='上午九点';
      new MutationObserver(entries=>{
        for(const entry of entries)for(const node of entry.addedNodes){
          if(node.textContent.includes(old))window.staleSeen=true;
        }
      }).observe(document.body,{childList:true,subtree:true});
    });
    p.on('request',req=>{if(req.url()===origin+'/api/delivered')result.receipts++;});
    await p.route(origin+'/api/'+method,async route=>{
      try{
        const response=await route.fetch({maxRedirects:0});
        assert(response.ok());
        result.requests++;result.held++;arrived.done();
        await release.promise;
        await route.fulfill({response});
      }catch{
        result.errors++;await route.abort().catch(()=>{});
      }finally{done.done();}
    },{times:1});
    await ask(p);
    await bounded(arrived.promise);
  }
  try{
    result.browser=browser.version();
    const ctx=await context(),isolated=await context();
    const main=await open(ctx),other=await open(isolated),sibling=await open(ctx,false);
    const peer=await open(ctx),manager=await open(ctx),editor=await open(ctx);
    result.stage='prepare';
    await click(editor,'#edit');
    await editor.fill('[name="name"]','尚未保存的改名');
    await click(peer,'[data-role="studio-cyan"]');
    await text(peer,'.heading','青蓝');
    await peer.waitForSelector('#question');
    await click(manager,'#edit');
    await manager.locator('#articles textarea').first().fill('星图馆今晚七点开放。');
    await click(manager,'#editor [type=submit]');
    await manager.waitForSelector('#activate');
    result.stage='delay';
    await delay(main,'present');
    await delay(sibling,'ask');
    await delay(other,'present');
    result.stage='activate';
    await apply(manager,'#activate');
    await manager.waitForSelector('#rollback');
    for(const page of [main,sibling,other])await page.waitForSelector('#reopen');
    held.forEach(x=>x.done());
    await bounded(Promise.all(waiting.map(x=>x.promise)));
    for(const page of [main,sibling,other]){
      await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
      if(await page.evaluate(()=>window.staleSeen)||await page.locator('#thread,#question').count())result.stale++;
    }
    result.old_receipts=result.receipts;
    assert.equal(result.stale+result.old_receipts,0);
    result.stage='independent';
    await ask(peer);
    await text(peer,'#thread','下午三点');
    await text(peer,'#status','已写入');
    await click(main,'#reopen');
    await text(main,'.version','v2');
    await ask(main);
    await text(main,'#thread','今晚七点');
    await text(main,'#status','已写入');
    assert.equal(result.receipts,1);
    result.stage='rollback';
    await apply(manager,'#rollback');
    await click(main,'#reopen');
    await text(main,'.version','v1');
    await ask(main);
    await text(main,'#thread','上午九点');
    await text(main,'#status','已写入');
    assert.equal(result.receipts,2);
    await apply(manager,'#toggle');
    await click(main,'#reopen');
    await text(main,'#thread','已停用');
    assert((await peer.innerText('#thread')).includes('下午三点'));
    assert.equal(await editor.inputValue('[name="name"]'),'尚未保存的改名');
    await Promise.all([other,editor,sibling,main].map(page=>page.close()));
    await isolated.close();
    result.stage='role3';
    await click(manager,'#new');
    for(const [name,value] of [['role','studio-iris'],['name','鸢尾'],['wake','你好鸢尾'],
          ['intro','我是自然馆的虚构讲解员。'],['tool-guide','请从北门进入。']])
      await manager.fill('[name="'+name+'"]',value);
    await click(manager,'#addArticle');
    await manager.fill('[aria-label="知识问题"]','今天几点开放');
    await manager.fill('[aria-label="知识答案"]','自然馆中午十二点开放。');
    await click(manager,'#editor [type=submit]');
    await text(manager,'h1','鸢尾');
    await text(manager,'#toggle','启动');
    await click(manager,'#toggle');
    await text(manager,'.badge','运行中');
    await click(manager,'#preview');
    await ask(manager);
    await text(manager,'#thread','中午十二点');
    await click(manager,'[data-tool="guide"]');
    await text(manager,'#thread','从北门进入');
    assert.equal(await manager.locator('#recall').count(),0);
    assert.doesNotMatch(await manager.innerText('#thread'),/上午九点|下午三点|今晚七点/);
    assert.doesNotMatch(await peer.innerText('#thread'),/中午十二点|上午九点|今晚七点/);
    result.stage='layout';
    for(const width of [320,375,390,768,960,1280,1920]){
      await manager.setViewportSize({width,height:850});
      assert(await manager.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth));
      result.widths++;
    }
    result.stage='checks';
    await peer.close();
    await click(manager,'[data-view="gates"]');
    await click(manager,'#run');
    await manager.locator('.step.done').first().waitFor();
    result.checks=await manager.locator('.step.done').count();
    assert.equal(result.checks,6);
    assert.equal(await manager.locator('#gates button').count(),0);
    await ctx.close();
    assert.equal(result.external+result.errors+result.http_errors,0);
    assert(result.watch>=6&&result.held===3);
    result.stage='done';
  }finally{
    held.forEach(x=>x.done());
    await browser.close();
  }
}
async function main(){
  const stats={stage:'start',windows:0,requests:0,external:0,errors:0,http_errors:0,
               watch:0,held:0,stale:0,receipts:0,widths:0};
  try{
    const raw=require('node:fs').readFileSync(0,'utf8').trim();
    await run(raw,stats);
  }catch(err){
    // No provider content, handoff URLs, DB state or stack traces in reports.
    stats.failure=err?.name==='TimeoutError'?'deadline':err?.name==='AssertionError'?'assertion':'runtime';
    process.exitCode=1;
  }
  process.stdout.write(JSON.stringify(stats)+'\n');
}
if(require.main===module)main();
module.exports={target};
