"""One disposable TURN allocation for an offline browser-to-aiortc test.

No CLI or configurable network destination. Both listeners bind IPv4 loopback.
The only permitted peer is a literal loopback ICE socket from our own answer.
Do not deploy this fixture. It implements only the browser operations in this test.
"""
import asyncio
from contextlib import suppress
import secrets
import struct
import sys

from aioice import stun
from aioice.turn import make_integrity_key


LOOP = '127.0.0.1'


async def finish_writes(transport):
    """Drain the last Windows overlapped send before closing this local socket.

    win32 Python 3.12 may miss connection_lost if close() races a UDP write.
    The public buffer counter can already be zero with one send in flight.
    This check happens only after capture. Never change an event loop policy.
    """
    if sys.platform != 'win32' or not hasattr(transport,'_write_fut'):
        return 0
    address = transport.get_extra_info('sockname')
    if not address or address[0] != LOOP:
        raise ValueError("Refusing to touch a non-local socket")
    waited = 0
    end = asyncio.get_running_loop().time() + 1.5
    while transport.get_write_buffer_size() or transport._write_fut is not None:
        if asyncio.get_running_loop().time() >= end:
            raise TimeoutError('Trial datagram did not drain')
        waited += 1
        pending = transport._write_fut
        if pending is not None and not pending.done():
            await asyncio.wait((pending,),timeout=.25)
        else:
            await asyncio.sleep(0)
    return waited


def only_loopback(sdp):
    ports = set()
    for line in sdp.splitlines():
        if not line.startswith("a=candidate:"):
            continue
        fields = line.split()
        if (len(fields) < 8 or fields[2].lower() != 'udp' or fields[4] != LOOP
                or fields[6:8] != ['typ','host'] or not 1024 <= int(fields[5]) <= 65535):
            raise ValueError("Expected the local ICE endpoint")
        ports.add(int(fields[5]))
    if len(ports) != 1:
        raise ValueError("Expected one BUNDLE socket")
    return (LOOP, ports.pop())


def data_indication(target, payload):
    # aioice 0.10.2 knows the method but does not register attribute 0x0013.
    # Keep the compatibility path local. Never patch package tables.
    msg = stun.Message(stun.Method.DATA,stun.Class.INDICATION,
                       attributes={'XOR-PEER-ADDRESS':target})
    if 'DATA' in stun.ATTRIBUTES_BY_NAME:
        msg.attributes['DATA'] = payload
        return bytes(msg)
    data = bytes(msg) + struct.pack('!HH',0x0013,len(payload)) + payload + bytes(stun.padding_length(len(payload)))
    return data[:2] + struct.pack('!H',len(data)-20) + data[4:]


def indication_payload(data):
    pos, value = 20, None
    while pos < len(data):
        kind, size = struct.unpack_from('!HH',data,pos)
        end = pos + 4 + size
        if kind == 0x0013:
            if value is not None:
                raise ValueError("Extra DATA")
            value = data[pos+4:end]
        pos = end + stun.padding_length(size)
    if value is None or pos != len(data):
        raise ValueError("Missing or truncated DATA")
    return value


class Endpoint(asyncio.DatagramProtocol):
    def __init__(self, receive):
        self.datagram_received = receive


class LabTurn:
    def __init__(self, transport):
        if transport not in ('tcp', 'udp'):
            raise ValueError("Expected tcp or udp")
        self.transport = transport
        self.realm = 'loopback.invalid'
        self.user = secrets.token_hex(12)
        self.password = secrets.token_hex(16)
        self.nonce = secrets.token_hex(12).encode('ascii')
        self.integrity = make_integrity_key(self.user, self.realm, self.password)
        self.server = self.front = self.peer = self.client = None
        self.target = self.remote = self.channel = None
        self.permission = self.allocated = False
        self.closed = False
        self.work = set()
        self.counts = dict(allocations=0, permits=0, bindings=0, inbound=0, outbound=0,
                           from_peer_bytes=0, rejected=0, overflow=0, peak_pending=0)

    async def __aenter__(self):
        loop = asyncio.get_running_loop()
        try:
            self.peer, _ = await loop.create_datagram_endpoint(
                lambda: Endpoint(self._from_peer),local_addr=(LOOP,0))
            self.local = self.peer.get_extra_info('sockname')
            if self.transport == 'udp':
                self.front, _ = await loop.create_datagram_endpoint(
                    lambda: Endpoint(self._from_udp),local_addr=(LOOP,0))
                self.port = self.front.get_extra_info('sockname')[1]
            else:
                self.server = await asyncio.start_server(self._tcp,LOOP,0)
                self.port = self.server.sockets[0].getsockname()[1]
            return self
        except BaseException:
            await self.__aexit__(None,None,None)
            raise

    def allow(self, sdp):
        if self.target is not None or self.closed:
            raise RuntimeError("Receiver already assigned or closed")
        self.target = only_loopback(sdp)

    def settings(self, port=None):
        if self.closed:
            raise RuntimeError("Relay closed")
        port = self.port if port is None else port
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("Invalid local port")
        return dict(urls=f"turn:{LOOP}:{port}?transport={self.transport}",
                    username=self.user,credential=self.password)

    async def __aexit__(self, *args):
        self.closed = True
        if self.server:
            self.server.close()
        if self.client:
            self.client.close()
        for item in tuple(self.work):
            item.cancel()
        await asyncio.gather(*tuple(self.work),return_exceptions=True)
        if self.server:
            await self.server.wait_closed()
        for sock in (self.front, self.peer):
            if sock:
                try:
                    await finish_writes(sock)
                finally:
                    sock.close()
        self.target = self.remote = None
        self.permission = self.allocated = False

    async def _tcp(self, reader, writer):
        address = writer.get_extra_info('peername')
        if address[0] != LOOP or self.client is not None or self.closed:
            writer.close()
            return
        task = asyncio.current_task()
        self.work.add(task)
        self.client = writer
        try:
            while not self.closed:
                head = await reader.readexactly(4)
                kind,n = struct.unpack('!HH',head)
                if kind >= 0x8000 or n > 16384:
                    self.counts['rejected'] += 1
                    return
                rest = (16 if kind < 0x4000 else 0) + n + stun.padding_length(n)
                self._receive(head + await reader.readexactly(rest), address)
        except (asyncio.IncompleteReadError,ConnectionError):
            pass
        finally:
            self.work.discard(task)
            self.client = None
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    def _from_udp(self, data, address):
        if not self.closed and address[0] == LOOP:
            self._receive(data,address)

    def _send(self, data, address):
        if self.closed or address[0] != LOOP:
            return
        if self.front is not None:
            self.front.sendto(data,address)
        elif self.client and not self.client.is_closing():
            pending = self.client.transport.get_write_buffer_size()
            self.counts['peak_pending'] = max(pending,self.counts['peak_pending'])
            if pending >= 4*1024*1024:
                self.counts['overflow'] += 1
                self.client.close()
                return
            self.client.write(data + bytes(stun.padding_length(len(data))))

    def _from_peer(self, data, address):
        if self.closed or not self.allocated or not self.permission or address != self.target:
            return
        if self.channel is None:
            packet = data_indication(self.target,data)
        else:
            packet = struct.pack("!HH",self.channel,len(data)) + data
        self.counts['outbound'] += 1
        self.counts['from_peer_bytes'] += len(data)
        self._send(packet,self.remote)

    def _deliver(self, payload):
        if self.target and self.allocated and self.permission and len(payload) <= 16384:
            self.peer.sendto(payload,self.target)
            self.counts['inbound'] += 1

    def _receive(self, data, address):
        if (self.closed or len(data)<4 or address[0]!=LOOP
                or self.remote is not None and address!=self.remote):
            return
        kind,n = struct.unpack("!HH",data[:4])
        if 0x4000 <= kind < 0x8000:
            if kind==self.channel and self.remote==address and len(data)>=4+n:
                self._deliver(data[4:4+n])
            return
        try:
            message = stun.parse_message(data,integrity_key=self.integrity)
            if (message.message_method == stun.Method.SEND and message.message_class == stun.Class.INDICATION
                    and 'DATA' not in message.attributes):
                message.attributes['DATA'] = indication_payload(data)
            self._handle(message,address)
        except (ValueError,KeyError,struct.error,UnicodeError):
            self.counts['rejected'] += 1

    def _handle(self, msg, address):
        attrs = msg.attributes
        method = msg.message_method
        if msg.message_class == stun.Class.INDICATION:
            if (method == stun.Method.SEND and self.remote==address and self.target
                    and attrs.get('XOR-PEER-ADDRESS')==self.target):
                self._deliver(attrs['DATA'])
            return
        if msg.message_class != stun.Class.REQUEST:
            return
        if method == stun.Method.BINDING:
            self._send(bytes(stun.Message(method,stun.Class.RESPONSE,msg.transaction_id,
                       {'XOR-MAPPED-ADDRESS':address})),address)
            return
        if 'MESSAGE-INTEGRITY' not in attrs:
            challenge = stun.Message(method,stun.Class.ERROR,msg.transaction_id,
                {'ERROR-CODE':(401,'Unauthorized'),'REALM':self.realm,'NONCE':self.nonce})
            self._send(bytes(challenge),address)
            return
        if (attrs.get('USERNAME')!=self.user or attrs.get('REALM')!=self.realm
                or attrs.get('NONCE')!=self.nonce):
            raise ValueError("Not the trial allocation")
        reply = {}
        if method == stun.Method.ALLOCATE:
            if attrs.get('REQUESTED-TRANSPORT') != 17<<24:
                raise ValueError("Expected peer datagrams")
            self.allocated = True
            self.remote = address
            self.counts['allocations'] += 1
            reply = {'XOR-RELAYED-ADDRESS':self.local,'LIFETIME':600,'XOR-MAPPED-ADDRESS':address}
        elif self.remote!=address:
            return
        elif method == stun.Method.REFRESH:
            self.allocated = bool(attrs.get('LIFETIME',600))
            reply = {'LIFETIME':600 if self.allocated else 0}
        elif self.allocated and method in (stun.Method.CREATE_PERMISSION,stun.Method.CHANNEL_BIND):
            if not self.target or attrs.get('XOR-PEER-ADDRESS')!=self.target:
                raise ValueError("Test permission limited to one socket")
            if method == stun.Method.CHANNEL_BIND:
                channel = attrs['CHANNEL-NUMBER']
                if not 0x4000<=channel<0x8000:
                    raise ValueError("Invalid channel")
                self.channel = channel
                self.counts['bindings'] += 1
            self.permission = True
            self.counts['permits'] += 1
        else:
            return
        response = stun.Message(method,stun.Class.RESPONSE,msg.transaction_id,reply)
        response.add_message_integrity(self.integrity)
        self._send(bytes(response),address)
