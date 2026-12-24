"""Calibrate the clock probe with local Edge, a numbered card and a pinned input.

No service ports, TURN, microphone or model. Only summary numbers are persisted.
"""
import argparse
import csv
import json
from pathlib import Path
from statistics import median
import subprocess

import numpy as np
from playwright.sync_api import sync_playwright
from rtc_media_clock import join, metrics, origins, clean_audio

HERE=Path(__file__).resolve().parent


def energy_check(raw, observations, clock, phase):
    """Corroborate audio ordering against an independent muted Web Audio tap.

    The tap has its own buffering. Do not subtract its fitted delay from
    clock evidence or interpret it as the sound at the user's speaker.
    """
    points=clean_audio(clock["audio"],origins([phase]))
    stamps=[a[0] for a in points]
    media=[a[1]*20 for a in points]
    pcm=np.frombuffer(raw,np.int16).astype(float)/32768.
    saved=np.asarray(observations,float)
    # At 48 kHz the energy window has a 10.67 ms half-width. Compare
    # centered windows against the source at 16 kHz.
    grid=np.arange(-170,171)
    def correlate(delay):
        t=saved[:,0]-1024/96-delay
        covered=(t>=stamps[0]) & (t<=stamps[-1])
        if covered.sum()<200:
            raise ValueError("Insufficient audio samples")
        index=np.rint(np.interp(t[covered],stamps,media)*16).astype(int)
        ref=np.sqrt(np.mean(np.take(pcm,index[:,None]+grid,mode='wrap')**2,axis=1))
        return float(np.corrcoef(ref,saved[covered,1])[0,1])
    r,ms=max((correlate(delay),delay) for delay in range(-95,96,2))
    if not np.isfinite(r):
        raise ValueError("Audio reference absent")
    return dict(energy_correlation=round(r,4),tap_offset_ms=ms)


def measure(pw,python,clip,offset):
    br=pw.chromium.launch(channel="msedge",headless=True,args=[
        "--allow-loopback-in-peer-connection","--disable-background-networking",
        "--no-first-run","--autoplay-policy=no-user-gesture-required"])
    errors=[]
    try:
        p=br.new_page()
        p.on("pageerror",lambda _:errors.append('script'))
        p.on("request",lambda _:errors.append('external'))
        p.route("**/*",lambda route:route.abort())
        p.add_script_tag(content=(HERE/'rtc_media_clock.cjs').read_text(encoding="utf8")
                         .split("module.exports")[0])
        p.evaluate((HERE/'rtc_clock_card.js').read_text(encoding="utf8"))
        p.wait_for_function("pc.iceGatheringState==='complete'",timeout=5000)
        offer=p.evaluate("()=>pc.localDescription.toJSON()")
        with subprocess.Popen([str(python),'-u','-B',str(HERE/'rtc_clock_sender.py'),str(clip),
                str(offset)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),encoding='utf8') as child:
            try:
                child.stdin.write(json.dumps(offer)+'\n')
                child.stdin.flush()
                answer=child.stdout.readline()
                if not answer:
                    raise ValueError("Loopback negotiation failed")
                p.evaluate('async ans=>await pc.setRemoteDescription(ans)',json.loads(answer))
                p.wait_for_timeout(9000)
                data=p.evaluate("""()=>{
                  clearInterval(timer);clearInterval(poll);
                  return {...report,clock:mediaClock,status:pc.connectionState,acState:ac.state};
                }""")
                final,_=child.communicate(input='finish\n',timeout=10)
                status=json.loads(final)
            finally:
                if child.poll() is None:
                    child.terminate()
        if (child.returncode or errors or data['errors'] or data['acState']!='running'
                or data['status']!='connected' or status['status']!='connected'):
            raise ValueError("Incomplete calibration")
        frames=[dict(frame=n,presentation_ms=p,display_ms=t) for n,p,t,_ in data['frames']]
        rows=join(data['clock'],[status['phase']],frames)
        labels={(n,p):value for n,p,t,value in data['frames']}
        wrong=sum(x['video_unit']!=labels.get((x['frame'],x['presentation_ms'])) for x in rows)
        return dict(browser=br.version,video_delay_ms=offset,card_errors=wrong,
                    **metrics(rows,len(frames)),
                    old_signed_ms=median(x[1] for x in data['stats']) if data['stats'] else None,
                    **energy_check(clip.read_bytes(),data['energy'],data['clock'],status['phase']))
    finally:
        br.close()


def replay(python,clip,dest):
    with sync_playwright() as pw, dest.open("x",encoding="utf8",newline="") as f:
        for i,offset in enumerate([0,160,-160,-160,160,0],1):
            row=dict(attempt=i,**measure(pw,python,clip,offset))
            if i==1:
                writer=csv.DictWriter(f,fieldnames=list(row),lineterminator='\n')
                writer.writeheader()
            writer.writerow(row)
            f.flush()
            print(i,offset,row['clock_result'],row['card_errors'],row['clock_signed_ms'],
                  row['old_signed_ms'],row['energy_correlation'],flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('aiortc_python',type=Path)
    parser.add_argument('year_pcm',type=Path)
    parser.add_argument('target_csv',type=Path)
    args=parser.parse_args()
    replay(args.aiortc_python.resolve(),args.year_pcm.resolve(),args.target_csv)
