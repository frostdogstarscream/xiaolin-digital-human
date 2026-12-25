"""Browser acceptance for the 2026-12-25 offline loopback inspection."""
from pathlib import Path
import argparse
from playwright.sync_api import sync_playwright

def exercise(page,errors,requests):
  totals=page.evaluate("""()=>{
    const seen={slots:0,frames:0,media:0,routes:0,incomplete:[],compare:0};
    for(const key of [...R,...M]){
      const video=M.includes(key),rows=video?D[key]:D.routes[key];
      for(const r of rows){
        select(key,r.slot);
        const body=$('app').innerText;
        if(!body.includes(r.slot)||/NaN|undefined|Infinity/.test(body))throw Error('display '+r.slot);
        seen.slots++;
        if(!ok(r)){
          if(!body.includes(labels[r.state]))throw Error('failed '+r.slot);
          seen.incomplete.push(r.slot);continue;
        }
        if(!video){seen.routes++;continue;}
        const view=inspect(r), info=view.info;
        if(!info.length||info.length!==r.frame.length||index!==view.longest||!$('chart')||!$('cursor'))throw Error('frames '+r.slot);
        let end=0;
        for(const p of info){
          if(!Number.isFinite(p.ms)||p.ms<end||p.i>0&&p.step<1)throw Error('time '+r.slot);
          end=p.ms;seen.frames++;
        }
        for(const i of [0,info.length-1]){
           focusFrame(r,i);
           if(Number($('cursor').value)!==i||!$('timeline').innerText.includes('#'+info[i].n))throw Error('range '+r.slot);
        }
        if(r.paired)seen.compare++;
        seen.media++;
      }
    }
    return seen;
  }""")
  print('all',totals)
  assert totals['slots']==152 and totals['frames']==73608 and totals['routes']==51 and totals['media']==99
  assert sorted(totals['incomplete'])==['C10','R08'] and totals['compare']==96
  count=0
  for ww in (320,360,375,390,414,550,640,661,755,756,768,820,970,971,1024,1140,1161,1280,1366,1440,1600,1920):
    page.set_viewport_size(dict(width=ww,height=875))
    for key,slot in [('proof','P06'),('origin','R08'),('proof','P21'),('profile','C22'),('profile','C10'),('repeat','S09'),('quality','')]:
      bad=page.evaluate("""([key,slot])=>{
       if(key==='quality'){tab=key;draw();}else select(key,slot);
       const bad=[];
       for(const el of document.querySelectorAll('.card,.row,.side,.rowSpread,.kpi,body,html,#timeline,.heatline,.details,.details>div,.summary,.bar')){
         if(el.scrollWidth>el.clientWidth+3)bad.push([el.className,el.scrollWidth,el.clientWidth]);
       }
       for(const cell of document.querySelectorAll('button[data-window]')){
         if(cell.offsetWidth<24||cell.offsetHeight<24)bad.push(['cell',cell.offsetWidth,cell.offsetHeight]);
       }
       return bad.slice(0,4);
      }""",[key,slot])
      if bad:print('layout',ww,key,slot,bad[:2]);count+=1
  print('layouts',154,'defects',count)
  assert not count and not requests and not errors

def check_view(file,preview=None):
 with sync_playwright() as p:
  browser=p.chromium.launch(channel='msedge',headless=True,args=['--disable-background-networking','--no-first-run','--mute-audio'])
  page=browser.new_page(viewport=dict(width=1440,height=965))
  requests=[]; errors=[]
  page.on('pageerror',lambda e:errors.append(str(e)[:160]))
  page.on('console',lambda m:errors.append(m.text[:154]) if m.type=='error' else None)
  def protect(route):
   if route.request.url==file.resolve().as_uri():route.continue_()
   else: requests.append(route.request.url[:8]);route.abort()
  page.route('**/*',protect)
  page.set_default_timeout(4000)
  page.goto(file.resolve().as_uri(),wait_until='load')
  click=page.click
  def widths():
   ans=page.evaluate('''()=>Array.from(document.querySelectorAll('.card,.side,.row,.rowSpread,.kpi,body,html,#timeline')).filter(x=>x.scrollWidth>x.clientWidth+2).map(v=>v.tagName+' '+v.className+' '+v.clientWidth+'|'+v.scrollWidth)''')
   if ans:print('overflow',ans)
   return not ans
  def snap(name,full=True):
   print(name,widths(),len(requests),len(errors),page.title())
   assert widths()
   if preview:
    page.screenshot(path=preview/('review-'+name+'.png'),full_page=full)
  try:
   assert '11.04 秒' in page.inner_text('#app')
   assert '0.00 秒' in page.inner_text('#app')
   snap('first')
   click('nav button[data-tab=media]')
   snap('frames')
   click('#nextGap')
   click('[data-step="1"]')
   click('[data-step="-1"]')
   click('[data-window="3"][data-row=C21]')
   page.select_option('#scale','audio')
   click('[data-case=tcp]')
   click('[data-slot=C10]')
   assert '失败' in page.locator('#timeline').inner_text()
   click('nav button[data-tab=quality]')
   snap('quality')
   click('[data-id=R08]')
   assert '失败' in page.inner_text('#app')
   page.set_viewport_size(dict(width=390,height=844))
   click('nav button[data-tab=media]')
   click('[data-case=weak]')
   click('[data-slot=C22]')
   snap('phone')
   exercise(page,errors,requests)
  finally:
   print('external',len(requests),'errors',errors[:6])
   browser.close()
  assert not requests and not errors


if __name__=='__main__':
 if not __debug__:
  raise SystemExit('Run without -O to enable acceptance checks')
 cli=argparse.ArgumentParser(description=__doc__)
 cli.add_argument('file',type=Path)
 cli.add_argument('--screens',type=Path)
 args=cli.parse_args()
 if args.screens:
  args.screens.mkdir(exist_ok=False)
 check_view(args.file,args.screens)
