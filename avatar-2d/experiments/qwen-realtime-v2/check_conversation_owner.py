"""Exercise the display bundle in a clean Edge context, with no external connections."""
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
FILES = ("rtc_transport.js", "performance_monitor.js", "capture_session.js", "demo.js")
PAGE = "https://avatar.invalid"

INIT = r"""
() => {
  window.applied=[];
  window.WebSocket=class Socket {
    static OPEN=1;
    constructor(){this.readyState=1;}
    close(){this.readyState=3;}
    send(text){applied.push(JSON.parse(text).type);}
  };
  window.opened=0;
  navigator.mediaDevices.getUserMedia=async()=>{opened++;throw Error('unexpected microphone');};
  HTMLMediaElement.prototype.play=function(){
    return new Promise((ok,no)=>{window.settle=ok;window.rejectPlay=no;});
  };
}
"""

CHECK = r"""
async () => {
  const d=window.qwenDemo;
  const roles=[{id:'amber',name:'Amber'},{id:'blue',name:'Blue'}];
  const el=id=>document.getElementById(id);
  const ok=(flag,key)=>{if(!flag)throw Error(key);};
  const arm=()=>{
    d.session='same';d.pc={connectionState:'connected',close(){}};
    d.ready=true;d.soundUnlocked=false;el('avatar').muted=true;
  };
  const open=()=>{controlConnect();arm();};
  arm();
  applyAvatarState('amber',roles);
  let old=askViaStage('one');
  settle();await old;
  ok(applied.join()==='text'&&d.soundUnlocked,'original turn');
  const marks=el('messages').childElementCount;
  ok(marks===1,'current transcript');
  d.events.push({type:'user_text',text:'first'});
  d.lastCapability={};d.lastResponse={};d.latency.history.push({});
  el('text').value='unsent';
  el('avatar').muted=true;
  old=askViaStage('two');
  releaseMedia();
  ok(!d.session&&!d.events.length&&!d.lastCapability&&!d.lastResponse&&!d.latency.history.length,
    'cleared state');
  ok(!el('messages').childElementCount&&!el('text').value&&!el('subtitle-user').textContent,
    'cleared transcript');
  open();settle();await old;
  ok(!d.soundUnlocked&&!el('messages').childElementCount,'late play');
  old=askViaStage('three');
  applyAvatarState('blue',roles);
  applyAvatarState('amber',roles);
  settle();await old;
  ok(applied.join()==='text'&&!d.soundUnlocked&&!el('messages').childElementCount,'role round trip');
  for(const run of [tryAutoEnterHolo,activateHoloSession]){
    d.wantMic=true;
    old=run();
    releaseMedia();open();settle();await old;
  }
  ok(opened===0,'stale device open');
  old=askViaStage('four');
  applyAvatarState('amber',roles);
  settle();await old;
  ok(applied.join()==='text,text'&&el('messages').childElementCount===1,'current owner after switch');
  const rows=el('messages').childElementCount;
  // Exercise stale API responses in the same page as the sender.
  const request=window.fetch;
  const leak=[];
  const check=(condition,source)=>{if(!condition)leak.push(source);};
  const records=title=>({embedding_model:'mock',rerank_model:'mock',namespace:'isolated',
    counts:{},audit:[],knowledge_documents:[{id:'example',title}]});
  let deferred,submitted=0;
  const wait=fn=>{window.fetch=()=>new Promise(res=>{deferred=res;});return fn();};
  const respond=async data=>{deferred({ok:true,json:async()=>data});};
  const change=()=>{
    applyAvatarState('blue',roles);
    applyAvatarState('amber',roles);
  };
  let work=wait(refreshCapabilities);
  await respond(records('A'));
  await work;
  ok(d.capabilities&&el('knowledge-documents').textContent.includes('A'),'owned knowledge');
  const detached=el('knowledge-documents').querySelector('button');
  el('knowledge-title').value='draft';
  change();
  check(!d.capabilities&&!el('knowledge-title').value&&!el('knowledge-documents').childElementCount,'cache');
  window.fetch=async(path,opt)=>{
    if(opt?.method==='DELETE')submitted++;
    return {ok:true,json:async()=>records('A')};
  };
  await detached.onclick();
  check(submitted===0,'detached delete');
  work=wait(refreshCapabilities);
  change();
  await respond(records('old reply'));
  await work;
  check(!d.capabilities&&!el('knowledge-documents').textContent,'old knowledge');
  work=wait(refreshLogs);
  change();
  await respond({counts:{total:99},entries:[]});
  await work;
  check(!el('logs-summary').textContent&&!el('logs-list').childElementCount,'old logs');
  work=wait(syncFayFromBackend);
  change();
  await respond({persona_name:'stale profile'});
  await work;
  check(!d.fay&&el('persona-name').textContent==='Amber','Fay');
  work=wait(()=>el('reload-settings').onclick());
  change();
  await respond({wake_word:'cached name',model:'mock'});
  await work;
  check(!d.settings&&el('wake-word-input').value!=='cached name','settings');
  work=wait(refreshCapabilities);
  await respond(records('writable'));
  await work;
  work=wait(()=>el('add-knowledge').onclick());
  ok(el('knowledge-content').disabled,'write is in flight');
  change();
  el('knowledge-content').value='next owner';
  window.fetch=async()=>({ok:true,json:async()=>records('current')});
  await respond({ids:['x']});
  await work;
  check(el('knowledge-content').value==='next owner'&&!el('knowledge-message').textContent,'late save');
  work=wait(()=>switchAvatar('blue'));
  releaseMedia();open();
  await respond({avatar_id:'blue',avatars:roles,settings:{model:'mock'}});
  await work;
  check(d.avatarId==='amber','stale switch');
  // Preserve newer results when a second read finishes first, even on one role.
  d.kiosk=false;
  work=wait(refreshCapabilities);
  window.fetch=async()=>({ok:true,json:async()=>({...records('managed'),
    knowledge_release:{release_id:'test',card_count:1}})});
  await refreshCapabilities();
  await respond(records('earlier'));
  await work;
  check(el('knowledge-documents').textContent.includes('managed')&&el('add-knowledge').disabled&&
        el('knowledge-documents').querySelector('button').disabled,'managed content');
  // Switching while the drawer is open must refresh as the new role.
  el('workbench-drawer').classList.remove('hidden');
  d.activeView='knowledge';
  window.fetch=async()=>({ok:true,json:async()=>records('blue files')});
  applyAvatarState('blue',roles);
  const tick=()=>new Promise(resolve=>setTimeout(resolve,0));
  await tick();
  check(el('knowledge-documents').textContent.includes('blue files')&&!el('add-knowledge').disabled
    &&el('add-knowledge').textContent==='入库资料','new role access');
  el('workbench-drawer').classList.add('hidden');d.activeView='chat';
  work=wait(refreshLogs);
  window.fetch=async()=>({ok:true,json:async()=>({counts:{total:17},entries:[]})});
  await refreshLogs();
  await respond({counts:{total:26},entries:[]});
  await work;
  check(el('logs-summary').textContent.includes('17'),'newer logs');
  const task=el('fay-task');
  task.selectedIndex=task.options.length-1;
  wait(()=>task.dispatchEvent(new Event('change')));
  check(task.disabled,'Fay save started');
  change();
  window.fetch=async()=>{submitted++;return {ok:true,json:async()=>({result:'successful'})};};
  await respond({config:{attribute:{additional:'sample'}}});
  await tick();
  check(!submitted&&!el('fay-task-status').textContent&&!d.fay,'chained submit');
  let blobs=0;
  const before=URL.createObjectURL;
  URL.createObjectURL=()=>{blobs++;return 'blob:unused';};
  work=wait(()=>el('export-logs').onclick());
  change();
  deferred({ok:true,blob:async()=>new Blob(['fake'])});
  await work;
  URL.createObjectURL=before;
  check(blobs===0,'old export');
  work=wait(()=>el('reload-settings').onclick());
  change();
  deferred({ok:false,text:async()=>'old error'});
  await work;
  check(!el('settings-message').textContent,'old error');
  applySettings({model:'mock',avatar_id:'amber',revision:7});
  let headers;
  window.fetch=async(path,options)=>{
    headers=options.headers;
    return {ok:true,json:async()=>({...records('swapped'),avatar_id:'blue'})};
  };
  await refreshCapabilities();
  check(headers['X-Demo-Session']==='same'&&headers['X-Demo-Avatar']==='amber'&&
    headers['X-Demo-Revision']==='7','ownership assertion');
  check(!el('knowledge-documents').textContent.includes('swapped'),'mismatched response');
  applyFaySummary({avatar_id:'blue',persona_name:'wrong'});
  applySettings({model:'x',avatar_id:'amber',revision:6});
  applySettings({model:'x',avatar_id:'blue',revision:8});
  check(d.settings.revision===7&&el('persona-name').textContent==='Amber','payload owner');
  window.fetch=request;
  ok(!leak.length,leak.join(', '));
  return {sent:applied.length,stale:applied.length-2,staleMic:opened,rows,staleUpdates:leak.length};
}
"""


def verify(page, html, script):
    errors = []
    blocked = []
    page.on("pageerror", lambda err: errors.append(str(err)[:140]))

    def serve(route):
        url = route.request.url.split("?")[0]
        if url == PAGE + "/":
            route.fulfill(body=html, content_type="text/html; charset=utf-8")
        elif url == PAGE + "/demo.js":
            route.fulfill(body=script, content_type="application/javascript; charset=utf-8")
        elif url == PAGE + "/api/weather":
            route.fulfill(json={})
        elif url == PAGE + "/api/poster":
            route.fulfill(status=204)
        else:
            blocked.append(route.request.resource_type)
            route.abort()

    page.route("**/*", serve)
    page.add_init_script("(" + INIT + ")()")
    page.goto(PAGE + "/", timeout=12000)
    if errors:
        raise AssertionError(errors)
    result = page.evaluate(CHECK)
    if errors or blocked:
        raise AssertionError((errors, blocked))
    return result


def main():
    html = (HERE / "index.html").read_bytes()
    script = b"\n".join((HERE / name).read_bytes() for name in FILES)
    with sync_playwright() as api:
        browser = api.chromium.launch(channel="msedge", headless=True,
            args=["--disable-background-networking", "--disable-component-update"])
        try:
            page = browser.new_page(service_workers="block")
            result = verify(page, html, script)
            print(json.dumps(dict(browser=browser.version, **result), allow_nan=False))
        finally:
            browser.close()


if __name__ == "__main__":
    main()
