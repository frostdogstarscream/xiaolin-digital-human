"""Fictional local tracks. Edge and aiortc. Probe decisions, never a live deployment."""
import argparse
import asyncio
from fractions import Fraction
import json
from pathlib import Path
from unittest.mock import patch

from aiortc import AudioStreamTrack, RTCConfiguration, RTCPeerConnection, RTCRtpSender, RTCSessionDescription, VideoStreamTrack
from av import VideoFrame
from playwright.async_api import async_playwright

from rtc_lab_turn import LOOP, only_loopback

HERE = Path(__file__).resolve().parent
GATEWAY = HERE.parents[2]/'avatar-2d/experiments/qwen-realtime-v2'
CASES = ('flow', 'blink', 'audio', 'video', 'both', 'late', 'held')


class Pattern(VideoStreamTrack):
    async def recv(self):
        ts, _ = await self.next_timestamp()
        frame = VideoFrame(320, 180, 'yuv420p')
        for i, plane in enumerate(frame.planes):
            value = 90+i*20 if i else 55 + int(ts//3000) % 120
            plane.update(bytes([value])*plane.buffer_size)
        frame.pts, frame.time_base = ts, Fraction(1, 90000)
        return frame


async def trial(browser, arm, case):
    page = await browser.new_page()
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    tracks = {'audio': AudioStreamTrack(), 'video': Pattern()}
    senders = {kind: pc.addTrack(track) for kind, track in tracks.items()}
    issues, cuts = [], []

    async def stop():
        expected = dict(audio=['audio'], video=['video'], both=['audio','video'], late=['video'])
        if case not in expected or cuts:
            raise ValueError('cut')
        cuts.append(case)
        for kind in expected[case]:
            senders[kind].replaceTrack(None)

    async def block(route):
        issues.append('network')
        await route.abort()

    try:
        await page.route('**/*', block)
        page.on('pageerror', lambda _: issues.append('page'))
        await page.expose_function('cutMedia', stop)
        await page.set_content('<!doctype html><video autoplay muted playsinline></video>')
        for file in (GATEWAY/'rtc_transport.js', HERE/'rtc_media_grace.cjs', HERE/'rtc_grace_local.cjs'):
            await page.add_script_tag(content=file.read_text('utf8'))
        video = next(t for t in pc.getTransceivers() if t.kind=='video')
        video.setCodecPreferences([c for c in RTCRtpSender.getCapabilities('video').codecs if c.name=='H264'])
        offer = await page.evaluate('graceLab.offer()')
        if 'a=candidate:' in offer:
            raise ValueError('offer')
        await pc.setRemoteDescription(RTCSessionDescription(sdp=offer,type='offer'))
        with patch('aioice.ice.get_host_addresses',return_value=[LOOP]):
            await pc.setLocalDescription(await pc.createAnswer())
        answer = pc.localDescription.sdp
        only_loopback(answer)
        result = await page.evaluate('args=>graceLab.measure(args)',dict(arm=arm,scenario=case,sdp=answer))
        if issues or cuts != ([case] if case in ('audio','video','both','late') else []):
            raise ValueError('scope')
        return result
    finally:
        for track in tracks.values():
            track.stop()
        await pc.close()
        await page.close()


def checked(r):
    arm, case = r['arm'], r['scenario']
    if arm not in ('A','B') or case not in CASES or r['physical'] is not True:
        return False
    if (arm=='A' or case=='blink') and r['reads']!=0:
        return False
    if arm=='B' and case!='blink' and not 0<=r['reads']<=17:
        return False
    if not all(type(r[k]) is int and r[k]>=0 for k in ('audio','video','frames','reads','strikes')):
        return False
    for k in ('audio','video'):
        stopped = case in ('both',k) or (k=='video' and case=='late')
        if stopped != (r[k]==0):
            return False
    if case not in ('both','video','late') and not r['frames']:
        return False
    if case in ('audio','video','both','late'):
        target = 6400 if case=='late' else 800
        if type(r['cut']) is not int or not target-5<=r['cut']<=target+250:
            return False
    elif r['cut'] is not None:
        return False
    if case=='blink' or (case=='flow' and arm=='B'):
        return r['expired'] is None and r['strikes']==0 and (case=='blink' or r['reads']>=3)
    if r['strikes']!=1 or type(r['expired']) is not int:
        return False
    if arm=='B' and case=='late':
        return r['cut']<=r['expired']<=r['cut']+1050
    threshold = 11500 if case=='held' and arm=='B' else 6000
    return threshold-15<=r['expired']<=threshold+240


async def run(dest, plan):
    dest.mkdir(exist_ok=False,parents=True)
    async with async_playwright() as client:
        browser = await client.chromium.launch(channel='msedge',headless=True,args=[
            '--allow-loopback-in-peer-connection','--disable-background-networking','--no-first-run',
            '--mute-audio','--autoplay-policy=no-user-gesture-required'])
        try:
            for i, (arm,case) in enumerate(plan):
                record = dict(index=i,arm=arm,scenario=case,edge=browser.version,valid=False)
                try:
                    data = await asyncio.wait_for(trial(browser,arm,case),timeout=28)
                    if data['arm']!=arm or data['scenario']!=case:
                        raise ValueError('unexpected result')
                    record.update(data,valid=checked(data))
                finally:
                    with (dest/f'M{i:03}.json').open('x',encoding='utf8') as f:
                        json.dump(record,f,sort_keys=True)
                    print(i,case,arm,record['valid'],record.get('expired'),record.get('reads'),flush=True)
        finally:
            await browser.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dest',type=Path)
    parser.add_argument('--phase',choices=['smoke','pilot','main'],default='smoke')
    args=parser.parse_args()
    order = 'AB' if args.phase=='pilot' else 'ABBA'
    series = [('B','flow')] if args.phase=='smoke' else [
        (a,c) for i,c in enumerate(CASES) for a in (order if i%2==0 else order.translate(str.maketrans('AB','BA')))]
    asyncio.run(run(args.dest,series))
