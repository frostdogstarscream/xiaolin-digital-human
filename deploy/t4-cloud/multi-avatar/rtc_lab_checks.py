"""Run explicitly in the avatar media venv. Deployment tools do not require aiortc."""
import asyncio
import struct
import unittest
from unittest.mock import Mock, patch

from aioice import stun
from rtc_lab import observe_sender, route
from rtc_lab_turn import LOOP, LabTurn, data_indication, indication_payload, only_loopback, finish_writes


HOST = 'a=candidate:abc 1 udp 1 127.0.0.1 57254 typ host\r\n'
TARGET = (LOOP,57254)
OWN = (LOOP,58001)


class FixtureTests(unittest.TestCase):
    def test_sdp(self):
        self.assertEqual(only_loopback(HOST*2),TARGET)
        for sdp in ['',HOST.replace(LOOP,'192.0.2.1'),HOST.replace('udp','tcp'),
                    HOST.replace('host','relay'),HOST.replace('57254','65536'),
                    HOST.replace('57254','80'),HOST+HOST.replace('57254','57255')]:
            with self.assertRaises(ValueError):
                only_loopback(sdp)

    def test_observed_only(self):
        message = dict(remoteLoop=True,protocol='udp',ice='connected',local='prflx',relay=None)
        self.assertEqual(route(message),'direct')
        for via in ['udp','tcp']:
            self.assertEqual(route(dict(message,local='relay',relay=via)),via)
        for changed in [dict(ice='disconnected'),dict(remoteLoop=False),dict(local='relay'),
                        dict(protocol='tcp'), dict(relay='tcp'),dict(local='other')]:
            with self.assertRaises(ValueError):
                route(dict(message,**changed))

    def test_data_interop(self):
        for payload in [b'a',b'abc',b'four',bytes(1145)]:
            with patch.dict(stun.ATTRIBUTES_BY_NAME):
                stun.ATTRIBUTES_BY_NAME.pop('DATA',None)
                opaque = data_indication(TARGET,payload)
            self.assertEqual(indication_payload(opaque),payload)
            parsed = stun.parse_message(opaque)
            self.assertEqual(parsed.attributes['XOR-PEER-ADDRESS'],TARGET)
            if 'DATA' in stun.ATTRIBUTES_BY_NAME:
                self.assertEqual(parsed.attributes['DATA'],payload)
            self.assertEqual(indication_payload(data_indication(TARGET,payload)),payload)
            with self.assertRaises(ValueError):
                indication_payload(opaque[:-1])
            with self.assertRaises(ValueError):
                indication_payload(opaque+opaque[20:])

    def relay(self):
        r = LabTurn('udp')
        r.local = (LOOP,58012)
        r.peer, r.front = Mock(),Mock()
        r.allow(HOST)
        return r

    def request(self, r, method, attrs, valid=True):
        token = dict(USERNAME=r.user,REALM=r.realm,NONCE=r.nonce)
        msg = stun.Message(method,stun.Class.REQUEST,attributes={**attrs,**token})
        if valid:
            msg.add_message_integrity(r.integrity)
        r._receive(bytes(msg),OWN)

    def test_permission(self):
        r = self.relay()
        with self.assertRaises(RuntimeError):
            r.allow(HOST)
        alloc = {'REQUESTED-TRANSPORT':17<<24}
        self.request(r,stun.Method.ALLOCATE,alloc,False)
        self.assertFalse(r.allocated)
        self.request(r,stun.Method.ALLOCATE,alloc)
        self.assertTrue(r.allocated)
        self.request(r,stun.Method.CREATE_PERMISSION,{'XOR-PEER-ADDRESS':(LOOP,57256)})
        self.assertFalse(r.permission)
        self.assertEqual(r.counts['rejected'],1)
        attrs = {'XOR-PEER-ADDRESS':TARGET}
        self.request(r,stun.Method.CHANNEL_BIND,dict(attrs,**{'CHANNEL-NUMBER':0x4001}))
        self.assertTrue(r.permission)
        body = struct.pack('!HH',0x4001,3) + b'abc'
        r._receive(body,(LOOP,58002))
        r._receive(body[:-1],OWN)
        r.peer.sendto.assert_not_called()
        r._receive(body,OWN)
        r.peer.sendto.assert_called_once_with(b'abc',TARGET)
        r.front.reset_mock()
        r._from_peer(b'abc',(LOOP,57255))
        r.front.sendto.assert_not_called()
        r._from_peer(b'abc',TARGET)
        r.front.sendto.assert_called_once_with(body,OWN)
        self.request(r,stun.Method.REFRESH,{'LIFETIME':0})
        r._receive(body,OWN)
        self.assertEqual(r.peer.sendto.call_count,1)

    def test_bad_settings(self):
        with self.assertRaises(ValueError):
            LabTurn('http')


class ReleaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_clock_both_arms(self):
        from aiortc import (RTCPeerConnection,RTCConfiguration,RTCBundlePolicy,
                            AudioStreamTrack,VideoStreamTrack)
        for arm in ('smooth','slice'):
            pc = RTCPeerConnection(RTCConfiguration(iceServers=[],bundlePolicy=RTCBundlePolicy.MAX_BUNDLE))
            try:
                audio = pc.addTrack(AudioStreamTrack())
                video = pc.addTrack(VideoStreamTrack())
                self.assertIs(audio.transport,video.transport)
                observe_sender(pc,video,arm)
                probe = pc.video_pacer
                self.assertEqual(probe.snapshot()['clock_bound'],1)
                self.assertEqual(probe.slice_tcp,arm=='slice')
                probe.observe_path({'route_id':3})
                self.assertEqual(probe.tcp_until>0,arm=='slice')
                probe.detach(pc)
                self.assertFalse(hasattr(pc,'video_pacer'))
            finally:
                await pc.close()


    async def test_loss_history_and_pacer_are_scoped_to_one_peer(self):
        from time import perf_counter
        from aiortc import (RTCPeerConnection, RTCConfiguration, RTCBundlePolicy,
                            AudioStreamTrack, VideoStreamTrack, rtcrtpsender)
        from aiortc.rtp import RtpPacket, RtcpRtpfbPacket, RTCP_RTPFB_NACK
        from rtc_history_lab import HistoryTrial, plan
        for item in (plan()[0], plan()[1], plan()[4]):
            with patch.object(rtcrtpsender, 'RTP_HISTORY_SIZE', 512):
                pc = RTCPeerConnection(RTCConfiguration(iceServers=[], bundlePolicy=RTCBundlePolicy.MAX_BUNDLE))
                try:
                    audio = pc.addTrack(AudioStreamTrack())
                    video = pc.addTrack(VideoStreamTrack())
                    delivered = []

                    async def send(data):
                        delivered.append(data)

                    video.transport._send_rtp = send
                    video._RTCRtpSender__rtx_payload_type = 102
                    trial = HistoryTrial(item)
                    trial.loss.bind(audio, video)
                    trial.install(pc, video, observe_sender)
                    self.assertEqual(rtcrtpsender.RTP_HISTORY_SIZE, trial.history)
                    pc.video_pacer.observe_path({'route_id': 3})
                    now = perf_counter()
                    trial.loss.begin(now-2.01)
                    h = video._RTCRtpSender__rtp_history
                    for i in range(602):
                        seq = (65535+i) % 65536
                        p = RtpPacket(payload_type=101, sequence_number=seq, timestamp=0,
                                      ssrc=video._ssrc, payload=b'X'*900)
                        h[seq % trial.history] = p
                        if not i:
                            self.assertTrue(trial.loss.discard(now, p.serialize()))
                    pc.video_pacer.last_seq = 600
                    nack = RtcpRtpfbPacket(fmt=RTCP_RTPFB_NACK, ssrc=32, media_ssrc=video._ssrc, lost=[65535])
                    await video._handle_rtcp_packet(nack)
                    trial.end_sample()
                    row, = trial.report()['trace']['packets']
                    self.assertEqual((row['first_age'], row['extended']), (601, 1))
                    self.assertEqual(row['first_hit'], int(trial.history == 1024))
                    self.assertEqual(len(delivered), row['first_hit'])
                    self.assertEqual(pc.video_pacer.snapshot()['history_misses'], 1-row['first_hit'])
                    pc.video_pacer.detach(pc)
                    self.assertNotIn('_retransmit', vars(video))
                    self.assertIs(video.transport._send_rtp, send)
                finally:
                    await pc.close()

    async def test_pending_udp_close(self):
        class Peer(asyncio.DatagramProtocol):
            def __init__(self):
                self.closed = asyncio.Event()
                self.calls = 0
            def connection_lost(self,exc):
                self.calls += 1
                self.closed.set()

        loop = asyncio.get_running_loop()
        for n in range(1,9):
            transport,p = await loop.create_datagram_endpoint(Peer,local_addr=(LOOP,0))
            try:
                for _ in range(n):
                    transport.sendto(bytes(48),transport.get_extra_info('sockname'))
                await finish_writes(transport)
                transport.close()
                await asyncio.wait_for(p.closed.wait(),.5)
                self.assertEqual(p.calls,1)
                self.assertTrue(transport.is_closing())
            finally:
                if not p.closed.is_set():
                    transport.abort()

    async def test_clean_exit(self):
        async with LabTurn('tcp') as r:
            reader,writer = await asyncio.open_connection(LOOP,r.port)
            writer.write(b'\x40')
            await writer.drain()
            await asyncio.sleep(0)
        self.assertTrue(r.closed)
        self.assertFalse(r.work)
        self.assertEqual(await asyncio.wait_for(reader.read(),2),b'')
        writer.close()
        await writer.wait_closed()
        with self.assertRaises(RuntimeError):
            r.settings()


if __name__=='__main__':
    unittest.main()
