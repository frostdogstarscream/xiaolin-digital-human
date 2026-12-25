"""Count delivery between the lab sender and its own loopback relay.

Only a transient RTP header tuple is compared. No payload, transport identifier,
address or sequence number is included in the report.
"""
from collections import defaultdict, deque
from contextlib import contextmanager
import socket
from struct import unpack_from
from time import perf_counter_ns

TARGET=1_048_576
TRIM=300
MAX=32_000
KINDS=('audio','video','repair')


def header(data):
    # SRTP keeps the RTP header. DTLS, STUN and RTCP are not media samples.
    if len(data)<12 or data[0]>>6!=2 or 192<=data[1]<=223:
        return None
    return unpack_from('!HII',data,2)


class Meter:
    def __init__(self,audio,video,repair):
        self.kinds=dict(zip((audio,video,repair),KINDS))
        if len(self.kinds)!=3:
            raise ValueError('Ambiguous local streams')
        self.index=defaultdict(deque)
        self.blocks={k:{} for k in KINDS}
        self.total=self.unmatched=self.errors=0
        self.first=None

    def sent(self,data,now):
        key=header(data)
        if not key:
            return
        if self.first is None:
            self.first=now
        if self.total>=MAX or key[2] not in self.kinds or now<self.first:
            raise ValueError('Unexpected test stream')
        self.total+=1
        self.index[key].append(now)
        # First and last submission time, packets, bytes, arrivals, peak wait.
        record=self.blocks[self.kinds[key[2]]].setdefault(key[1],[now,now,0,0,0,0])
        record[1]=now
        record[2]+=1
        record[3]+=len(data)

    def received(self,data,now):
        key=header(data)
        if not key:
            return
        if not self.index.get(key):
            self.unmatched+=1
            return
        sent=self.index[key].popleft()
        if now<sent:
            raise ValueError('Non-monotonic timer')
        record=self.blocks[self.kinds[key[2]]][key[1]]
        record[4]+=1
        record[5]=max(record[5],now-sent)

    def report(self,now):
        if self.first is None:
            raise ValueError('Empty trial')
        data=dict(total=self.total,unmatched=self.unmatched,errors=self.errors,
                  duration_us=(now-self.first)//1000)
        for kind,items in self.blocks.items():
            # Only closed windows contribute to the primary loss measure.
            # Keep the tail visible even when packets are still in flight.
            data[kind]=[[(first-self.first)//1000,(last-self.first)//1000,
                        count,length,received,peak//1000]
                        for first,last,count,length,received,peak in items.values()]
        return data


@contextmanager
def instrument(arm,report,relay,audio,video):
    """Instrument only the selected private ingress, before any media can start."""
    if arm not in ('A','B') or audio.transport is not video.transport:
        raise ValueError('Expected one isolated BUNDLE pair')
    if relay is None:
        yield
        return
    peer=relay.peer
    sock=peer.get_extra_info('socket')
    if sock.getsockname()[0]!='127.0.0.1' or not relay.allocated or not relay.target or relay.target[0]!='127.0.0.1':
        raise ValueError('Private relay required')
    before=sock.getsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF)
    if arm=='B':
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,TARGET)
    actual=sock.getsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF)
    if actual!=(TARGET if arm=='B' else before):
        raise ValueError('Unexpected receive queue')
    meter=Meter(audio._ssrc,video._ssrc,video._rtx_ssrc)
    proto=peer.get_protocol()
    ice=audio.transport.transport
    send=ice._send
    accept=proto.datagram_received

    async def record(data):
        try:
            meter.sent(data,perf_counter_ns())
            await send(data)
        except Exception:
            meter.errors+=1
            raise

    def receive(data,remote):
        if remote==relay.target:
            meter.received(data,perf_counter_ns())
        accept(data,remote)

    ice._send=record
    proto.datagram_received=receive
    try:
        yield
    finally:
        ice._send=send
        proto.datagram_received=accept
        if meter.total:
            report['ingress']=dict(arm=arm,before=before,actual=actual,**meter.report(perf_counter_ns()))
