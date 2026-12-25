"""Exercise an early route classification using two synthetic, in-page peers."""
from pathlib import Path
from playwright.sync_api import sync_playwright


def rehearse(page):
    return page.evaluate("""async()=>{
      const peers=[0,1].map(()=>new RTCPeerConnection({iceServers:[],bundlePolicy:'max-bundle'}));
      const [a,b]=peers;
      let live=true, timers=[], reports=[];
      const out={readyState:1,bufferedAmount:0,send:s=>{
        const msg=JSON.parse(s);
        if(Object.keys(msg).sort().join(',')!=='route,session,type'||msg.session!=='synthetic'||
           msg.type!=='initial_route')throw Error('unexpected data');
        reports.push(msg.route);
      }};
      const deadline=new Promise((_,reject)=>{
        timers.push(setTimeout(()=>reject(Error('loopback timeout')),7500));
      });
      const until=(pc,what,done)=>new Promise(resolve=>{
        if(done())return resolve();
        const change=()=>{if(done()){pc.removeEventListener(what,change);resolve();}};
        pc.addEventListener(what,change);
      });
      async function local(pc,sdp){
        await pc.setLocalDescription(sdp);
        await until(pc,'icegatheringstatechange',()=>pc.iceGatheringState==='complete');
        return pc.localDescription;
      }
      const lookup=AvatarTransport.initialReporter(a,out,'synthetic',()=>live);
      const read=new Promise(resolve=>a.addEventListener('connectionstatechange',async()=>{
        if(a.connectionState==='connected')resolve(await lookup());else lookup.interrupt();
      }));
      try{
        const task=async()=>{
          a.createDataChannel('local-proof');
          await b.setRemoteDescription(await local(a,await a.createOffer()));
          await a.setRemoteDescription(await local(b,await b.createAnswer()));
          const result=await read;
          return {first:result,duplicate:await lookup(),direct:reports.length===1&&reports[0]===1};
        };
        return await Promise.race([task(),deadline]);
      }finally{
        live=false;timers.forEach(clearTimeout);peers.forEach(pc=>pc.close());
      }
    }""")


def main():
    with sync_playwright() as service:
        browser=service.chromium.launch(channel="msedge",headless=True,
                                        args=["--disable-background-networking"])
        try:
            page=browser.new_page()
            page.route("**/*",lambda route:route.abort())
            page.add_script_tag(path=str(Path(__file__).with_name("rtc_transport.js")))
            results=[rehearse(page) for _ in range(4)]
            print(browser.version,results)
            if any(r!={"first":True,"duplicate":False,"direct":True} for r in results):
                raise RuntimeError("Unverified local path")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
