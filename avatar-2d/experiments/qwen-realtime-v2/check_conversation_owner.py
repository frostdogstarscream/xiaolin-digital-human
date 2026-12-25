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
  return {sent:applied.length,stale:applied.length-2,staleMic:opened,rows:el('messages').childElementCount};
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
