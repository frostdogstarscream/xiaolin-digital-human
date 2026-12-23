"""Optional cloud settings shared by the Linux presentation and speech processes."""
import base64
import hashlib
import hmac
import os
import shutil
import time
from pathlib import Path


def allowed_origins(port):
    origins = {f'http://127.0.0.1:{port}', f'http://localhost:{port}'}
    public = os.environ.get('XIAOLIN_PUBLIC_ORIGIN', '').rstrip('/')
    if public:
        origins.add(public)
    return origins


def ffmpeg_path(root):
    configured = os.environ.get('XIAOLIN_FFMPEG')
    if configured:
        return Path(configured)
    if os.name == 'nt':
        return root.parent / 'fay-ue4/runtime/fay-local/app/test/ovr_lipsync/ffmpeg/bin/ffmpeg.exe'
    executable = shutil.which('ffmpeg')
    if not executable:
        raise RuntimeError('FFmpeg is unavailable')
    return Path(executable)


def ice_servers():
    host = os.environ.get('XIAOLIN_TURN_HOST')
    if not host:
        return []
    secret = Path(os.environ['XIAOLIN_TURN_SECRET_FILE']).read_bytes().strip()
    port = int(os.environ.get('XIAOLIN_TURN_PORT', '3478'))
    identity = 'xiaolin'
    if os.getenv('PEIZONG_PREVIEW') == '1':
        identity = 'peizong-d-6444' if os.getenv('QWEN_DEMO_ORIGIN','').endswith(':6444') else 'peizong-stage'
    username = f'{int(time.time()) + 3600}:{identity}'
    credential = base64.b64encode(hmac.new(secret, username.encode(), hashlib.sha1).digest()).decode()
    transports = os.environ.get('XIAOLIN_TURN_TRANSPORTS', 'udp,tcp').split(',')
    if not transports or any(t not in ('udp','tcp') for t in transports):
        raise RuntimeError('Invalid TURN transport configuration')
    return [{'urls': [f'stun:{host}:{port}']},
            {'urls': [f'turn:{host}:{port}?transport={transport}' for transport in transports],
             'username': username, 'credential': credential}]


def ice_budget(remote, timeout):
    """Use a short deadline only for peers already offering both UDP routes."""
    kinds = {c.type for c in remote if c.component == 1 and c.transport.lower() == 'udp'}
    if os.getenv('PEIZONG_PREVIEW') == '1' and 'relay' in kinds:
        return min(timeout, .35)
    return min(timeout, .20) if {'srflx', 'relay'} <= kinds else timeout


def _relay_address(addr, source, target):
    if addr[0] == source and 10000 <= addr[1] <= 10049:
        return (target, addr[1])
    return addr


def configure_rtc():
    if not os.environ.get('XIAOLIN_TURN_HOST'):
        return
    from aiortc import RTCPeerConnection, RTCConfiguration, RTCIceServer
    from aiortc import rtcicetransport
    from aioice import ice
    import asyncio
    import socket
    from server import rtc_manager
    if getattr(rtc_manager.RTCPeerConnection, '_xiaolin_cloud', False):
        return

    protocol_type = ice.StunProtocol
    public = os.getenv('XIAOLIN_TURN_HOST')
    private = os.getenv('XIAOLIN_BIND_IP')
    mapped = (os.getenv('PEIZONG_PREVIEW') == '1' and private and public != private
              and os.getenv('PEIZONG_LOCAL_TURN') == '1')
    if mapped:
        from ipaddress import IPv4Address
        IPv4Address(public)
        IPv4Address(private)
        # 94's coturn advertises the public IP of this host, whose NAT
        # cannot hairpin. Keep ICE's candidate identities on the public IP.
        class LocalRelayProtocol(ice.StunProtocol):
            def datagram_received(self, data, addr):
                return super().datagram_received(data, _relay_address(addr, private, public))

            def send_stun(self, message, addr):
                return super().send_stun(message, _relay_address(addr, public, private))

            async def send_data(self, data, addr):
                return await super().send_data(data, _relay_address(addr, public, private))

        protocol_type = LocalRelayProtocol

    class BoundedIceConnection(ice.Connection):
        async def add_remote_candidate(self, remote_candidate):
            # Firefox may offer a separate RTCP component even with rtcp-mux.
            # Only accept components this transport actually negotiated.
            if mapped and remote_candidate is not None and remote_candidate.component not in self._components:
                return
            await super().add_remote_candidate(remote_candidate)

        async def get_component_candidates(self, component, addresses, timeout=5):
            loop = asyncio.get_running_loop()
            candidates = []
            protocols = []
            bind_ip = os.environ.get('XIAOLIN_BIND_IP')
            if bind_ip:
                addresses = [address for address in addresses if address == bind_ip]
            for address in addresses:
                protocol = None
                minimum = int(os.environ.get('XIAOLIN_ICE_MIN_PORT', '49210'))
                maximum = int(os.environ.get('XIAOLIN_ICE_MAX_PORT', '49259'))
                for port in range(minimum, maximum + 1):
                    try:
                        transport, protocol = await loop.create_datagram_endpoint(
                            lambda: protocol_type(self), local_addr=(address, port))
                        break
                    except OSError:
                        continue
                if protocol is None:
                    raise RuntimeError('The cloud ICE UDP port pool is exhausted')
                transport.get_extra_info('socket').setsockopt(
                    socket.SOL_SOCKET, socket.SO_RCVBUF, ice.turn.UDP_SOCKET_BUFFER_SIZE)
                sock = transport.get_extra_info('socket')
                # This socket belongs to one ICE allocation. Never change host sysctls.
                if os.environ.get('XIAOLIN_RTP_SNDBUF') == '1':
                    try:
                        if sock.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF) < 4*1024*1024:
                            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4*1024*1024)
                    except OSError:
                        pass
                protocol.local_candidate = ice.Candidate(
                    foundation=ice.candidate_foundation('host', 'udp', address),
                    component=component, transport='udp', priority=ice.candidate_priority(component, 'host'),
                    host=address, port=transport.get_extra_info('sockname')[1], type='host')
                protocols.append(protocol)
                # Advertise the port-preserving 1:1 NAT address, while the
                # protocol and server-reflexive checks keep the real socket.
                candidate = protocol.local_candidate
                if mapped and address == private:
                    from copy import copy
                    candidate = copy(candidate)
                    candidate.host = public
                candidates.append(candidate)
            self._protocols += protocols
            if protocols:
                timeout = ice_budget(self.remote_candidates, timeout)
            deadline = loop.time() + timeout
            tasks = [asyncio.create_task(ice.server_reflexive_candidate(protocol, self.stun_server))
                     for protocol in protocols if self.stun_server and ':' not in protocol.local_candidate.host]
            # Native TURN owns its transports. STUN started concurrently and
            # must never receive another full timeout after TURN has finished.
            try:
                candidates += await super().get_component_candidates(component, [], timeout)
                if tasks:
                    await asyncio.wait(tasks, timeout=max(0, deadline - loop.time()))
                    for task in tasks:
                        if task.done() and not task.cancelled() and task.exception() is None:
                            candidates.append(task.result()[0])
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            return candidates

    rtcicetransport.Connection = BoundedIceConnection

    class CloudPeerConnection(RTCPeerConnection):
        _xiaolin_cloud = True

        def __init__(self, configuration=None):
            servers = [RTCIceServer(**item) for item in ice_servers()]
            super().__init__(RTCConfiguration(iceServers=servers))

    # Only the pinned RTC manager uses this factory; vendor files stay intact.
    rtc_manager.RTCPeerConnection = CloudPeerConnection
