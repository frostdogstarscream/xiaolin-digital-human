"""Local-only WebSocket retirement receipt, no model or GPU. Run with Python and Edge."""
import asyncio
from collections import Counter
import json
from pathlib import Path
import sys
from types import SimpleNamespace as Slot
from aiohttp import web
from playwright.async_api import async_playwright

GATEWAY = Path(__file__).resolve().parents[3]/'avatar-2d/experiments/qwen-realtime-v2'
sys.path.insert(0,str(GATEWAY))
from session_lifecycle import SessionLifetime, STANDBY_RELEASED


class LocalOwner(Slot):
    pass


async def check():
    router=web.Application()
    transport=(GATEWAY/'rtc_transport.js').read_text(encoding='utf8')
    seen=Counter()
    codes={}
    async def socket(request):
        ws=web.WebSocketResponse()
        await ws.prepare(request)
        mode=request.match_info['mode']
        data=await ws.receive_json(timeout=3)
        if data!={'type':'release_standby'} or mode not in ('receipt','incomplete','late'):
            raise ValueError('Unexpected local control message')
        seen[mode]+=1
        async def peer_close():
            await asyncio.sleep(1.8 if mode=='late' else .06)
            if mode!='incomplete':
                owner.pc.connectionState='closed'
        owner=LocalOwner(created_at=0,gateway=Slot(),ws=ws,pc=Slot(close=peer_close,connectionState='connected'),
                   player=Slot(audio=Slot(_queue=[]),video=Slot(_queue=[])),
                   stop_listening=lambda:asyncio.sleep(0),provider=None,reader=None,
                   p=None,background=set(),closed=False)
        lifetime=SessionLifetime(owner)
        await lifetime.close(STANDBY_RELEASED,list.clear)
        codes[mode]=lifetime.media_released
        return ws
    async def index(request):
        return web.Response(content_type='text/html',text='<!doctype html><title>Loopback</title>')
    router.add_routes([web.get('/',index),web.get('/{mode:receipt|incomplete|late}',socket)])
    runner=web.AppRunner(router,access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner,'127.0.0.1',0).start()
        origin='http://127.0.0.1:'+str(runner.addresses[0][1])
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(headless=True,channel='msedge',
                                            args=['--disable-background-networking','--no-first-run'])
            try:
                page=await browser.new_page()
                await page.route('**/*',lambda r:r.continue_() if r.request.url==origin+'/' else r.abort())
                await page.goto(origin+'/')
                await page.add_script_tag(content=transport)
                trials=await page.evaluate("""async()=>{
                  async function trial(mode){
                    const ws=new WebSocket('ws://'+location.host+'/'+mode);
                    const t=()=>Math.round(performance.now());
                    await new Promise((ok,fail)=>{ws.onopen=ok;ws.onerror=fail;});
                    let count=0, ack=null, status=null;
                    ws.addEventListener('close',e=>{status=e.code;});
                    const start=t();
                    const cancel=AvatarTransport.requestStandbyRelease(ws,()=>{count++;ack=t()-start;});
                    await new Promise(ok=>setTimeout(ok,1500));
                    cancel();
                    await new Promise(ok=>setTimeout(ok,800));
                    return {mode,status,count,ack};
                  }
                  return await Promise.all(['receipt','incomplete','late'].map(trial));
                }""")
                if (any(seen[w['mode']]!=1 for w in trials) or len(codes)!=3 or
                        not codes['receipt'] or codes['incomplete'] or
                        not all(w['count']==int(w['mode']=='receipt') for w in trials) or
                        trials[0]['status']!=STANDBY_RELEASED or not 50<=trials[0]['ack']<1500 or
                        trials[1]['status']!=1000):
                    raise RuntimeError('Unexpected control path '+str(trials))
                return dict(edge=browser.version,results=trials)
            finally:
                await browser.close()
    finally:
        await runner.cleanup()


if __name__=='__main__':
    print(json.dumps(asyncio.run(check())))
