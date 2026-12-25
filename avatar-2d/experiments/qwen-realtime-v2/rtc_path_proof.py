"""Optional, data-only preflight for a standby route change.

The caller owns validation gating, the signaling socket and session lifetime.
Never accept a destination address or a browser SDP. Only authenticated ICE
checks arriving at our own gathered socket can establish the return path.
"""
import asyncio
from collections import deque
from ipaddress import IPv4Address
import re
import time


LABEL = 'avatar-path-v1'
TICKET = re.compile('[0-9a-f]{32}')
FIELDS = {'type','ticket','tier','ufrag','password','fingerprint'}


def offer(data):
    if (type(data) is not dict or data.keys()!=FIELDS or data['type']!='route_check'
            or type(data['tier']) is not int or data['tier'] not in (0,1)
            or not all(type(data[k]) is str for k in FIELDS-{'tier'})
            or not TICKET.fullmatch(data['ticket'])
            or not re.fullmatch('[A-Za-z0-9+/]{4,64}',data['ufrag'])
            or not re.fullmatch('[A-Za-z0-9+/]{22,128}',data['password'])
            or not re.fullmatch('(?:[A-Fa-f0-9]{2}:){31}[A-Fa-f0-9]{2}',data['fingerprint'])):
        raise ValueError('Malformed check')
    # A single SCTP association. No audio, video, mDNS or caller supplied ICE candidates.
    return '\r\n'.join(('v=0','o=- 1 2 IN IP4 127.0.0.1','s=-','t=0 0','a=group:BUNDLE 0',
        'm=application 9 UDP/DTLS/SCTP webrtc-datachannel','c=IN IP4 0.0.0.0','a=mid:0',
        'a=ice-ufrag:'+data['ufrag'],'a=ice-pwd:'+data['password'],'a=ice-options:trickle',
        'a=fingerprint:sha-256 '+data['fingerprint'],'a=setup:actpass',
        'a=sctp-port:5000','a=max-message-size:1024',''))


def checked_answer(sdp,host):
    # Only the explicitly mapped host candidate is usable for this trial.
    lines=sdp.splitlines()
    media=[line for line in lines if line.startswith('m=')]
    ice=[line.split() for line in lines if line.startswith('a=candidate:')]
    if (len(media)!=1 or not media[0].startswith('m=application ') or len(ice)!=1 or
            len(ice[0])<8 or ice[0][1]!='1' or ice[0][2].lower()!='udp' or ice[0][4]!=host
            or ice[0][6:8]!=['typ','host'] or not 1024<=int(ice[0][5])<=65535):
        raise ValueError('Unexpected preflight path')
    return sdp


class StandbyProof:
    """At most one disposable peer and two attempts per 25 seconds per session."""
    def __init__(self,host,ready,background,emit,*,clock=time.monotonic):
        self.host=str(IPv4Address(host))
        self.ready=ready
        self.background=background
        self.emit=emit
        self.clock=clock
        self.starts=deque()
        self.current=None
        self.task=None
        self.counts=dict(started=0,opened=0,replied=0,closed=0,failed=0,denied=0)

    def accept(self,data):
        if type(data) is not dict:
            return False
        if data.get('type')=='route_done':
            if self.current and self.current[0]==data.get('ticket'):
                self.current[1].set()
                return True
            return False
        closing=self.task is not None and not self.task.done()
        if (closing and self.current and not self.current[1].is_set()) or not self.ready():
            self.counts['denied']+=1
            return False
        now=self.clock()
        while self.starts and now-self.starts[0]>=25:
            self.starts.popleft()
        if len(self.starts)>=2:
            self.counts['denied']+=1
            return False
        try:
            sdp=offer(data)
        except ValueError:
            self.counts['denied']+=1
            return False
        self.starts.append(now)
        self.current=(data['ticket'],asyncio.Event())
        self.task=self.background(self._run(sdp,*self.current,self.task if closing else None))
        self.counts['started']+=1
        return True

    async def _run(self,sdp,ticket,done,previous):
        from aiortc import RTCPeerConnection, RTCConfiguration
        pc=None
        try:
            if previous:
                await asyncio.shield(previous)
            if not self.ready() or done.is_set():
                return
            pc=RTCPeerConnection(RTCConfiguration(iceServers=[]))
            self.counts['opened']+=1
            await asyncio.wait_for(self._exchange(pc,sdp,ticket,done),3.5)
        except Exception:
            self.counts['failed']+=1
        finally:
            if self.current and self.current[1] is done:
                self.current=None
            if pc is not None:
                await pc.close()
                self.counts['closed']+=1

    async def _exchange(self,pc,sdp,ticket,done):
        from aiortc import RTCSessionDescription
        claimed=False

        @pc.on('datachannel')
        def received(channel):
            nonlocal claimed
            if (claimed or channel.label!=LABEL or channel.protocol or done.is_set() or not self.ready()):
                done.set()
                return
            claimed=True
            sent=False

            @channel.on('message')
            def message(value):
                nonlocal sent
                if (sent or value!='check:'+ticket or done.is_set() or not self.ready()
                        or channel.readyState!='open'):
                    done.set()
                    return
                sent=True
                channel.send('ok:'+ticket)
                self.counts['replied']+=1

            channel.on('close',done.set)

        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp,type='offer'))
        if not self.ready() or done.is_set():
            return
        await pc.setLocalDescription(await pc.createAnswer())
        answer=checked_answer(pc.localDescription.sdp,self.host)
        if not self.ready() or done.is_set():
            return
        await self.emit('route_answer',ticket=ticket,sdp=answer)
        while self.ready() and not done.is_set():
            try:
                await asyncio.wait_for(done.wait(),.1)
            except asyncio.TimeoutError:
                pass


def enabled(policy,flag,*,root=None):
    from pathlib import Path
    root=Path('/formal') if root is None else root
    if not flag or policy.trial!='b3' or not (root/'.validating').is_file() or (root/'activated.json').exists():
        return False
    if (flag!='1' or not policy.slice_tcp or not policy.relay_recovery or policy.standby_release
            or policy.stats_timeout or not policy.bundle_host):
        raise ValueError('Isolate route proof on the mapped relay recovery trial')
    IPv4Address(policy.bundle_host)
    return True


def bind(owner,origin,*,root=None):
    from pathlib import Path
    root=Path('/formal') if root is None else root
    gateway=owner.gateway
    if (origin!='https://127.0.0.1:6445' or not owner.acceptance
            or not enabled(gateway.transport,'1',root=root)):
        return None

    def ready():
        return (gateway.owner is owner and not owner.closed and not owner.ws.closed and not owner.awake
                and owner.wake_listening and not owner.provider and not owner.fay_active and not owner.user_speaking
                and not owner.playback_active and owner.idle.is_set() and owner.pc is not None
                and owner.pc.connectionState=='connected' and owner.player is not None
                and owner.lifetime.negotiating is None and (root/'.validating').is_file()
                and not (root/'activated.json').exists())

    return StandbyProof(gateway.transport.bundle_host,ready,owner.background_task,owner.emit)
