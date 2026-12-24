import asyncio
from collections import Counter
from copy import deepcopy
from pathlib import Path
import tempfile
from types import SimpleNamespace as Bag
import unittest

from aiortc import (AudioStreamTrack, RTCPeerConnection, RTCConfiguration,
                    VideoStreamTrack, codecs)
from rtc_transport import TransportPolicy, negotiate_media
from video_policy import MainPreparation, main_encoder


class Stub:
    def __init__(self):
        self.rate=8_000_000
        self.sps=b'\x67\x4d\x00\x2a'
        self.payload=[b'\x65abc']

    @property
    def target_bitrate(self):
        return self.rate

    @target_bitrate.setter
    def target_bitrate(self,value):
        self.rate=value

    def _new_codec(self,width,height):
        return Bag(bit_rate=self.rate,gop_size=100,profile='Baseline',
                   options={'preset':'p4','profile':'baseline','tune':'ull','level':'4.2',
                            'rc':'cbr','bf':'0','delay':'0','rc-lookahead':'0'})

    def open_display(self):
        self.codec=self._new_codec(1080,1920)
        self.applied=self.codec.options.pop('profile')

    def _encode_frame(self, frame, force_keyframe):
        if self.sps:
            yield self.sps
        yield from self.payload


class MainOptions(unittest.TestCase):
    def test_explicit_and_isolated_only(self):
        env={'AVATAR_RTC_TRIAL':'b3','AVATAR_RTC_MAIN':'6800','AVATAR_RTC_SLICE':'1'}
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            def resolve(studio=True,**updates):
                return TransportPolicy.resolve(studio=studio,root=root,bundle_host=None,env={**env,**updates}).summary()
            self.assertNotIn('main_kbps',resolve())
            (root/'.validating').touch()
            self.assertEqual(resolve()['main_kbps'],6800)
            self.assertNotIn('main_kbps',resolve(False))
            self.assertNotIn('main_kbps',resolve(AVATAR_RTC_TRIAL='stable'))
            self.assertNotIn('main_kbps',resolve(AVATAR_RTC_MAIN=''))
            for k in ('SLICE','YIELD','MAIN','TX_TRACE','SMALL','BUFFER','RELAY_RECOVERY','REPAIR_METER','RELAY_START'):
                with self.subTest(k=k),self.assertRaises(ValueError):
                    resolve(**{'AVATAR_RTC_'+k:'0' if k=='SLICE' else '1'})
            (root/'activated.json').touch()
            self.assertNotIn('main_kbps',resolve())

    def test_feedback_reopen_and_isolation(self):
        e=main_encoder(Stub)
        self.assertEqual((e.codec.bit_rate,e.codec.profile,e.applied),(6_800_000,'Main','main'))
        e.target_bitrate=4_000_000
        e.open_display()
        self.assertEqual((e.codec.bit_rate,e.applied),(4_000_000,'main'))
        e.target_bitrate=9_000_000
        self.assertEqual(e.target_bitrate,6_800_000)
        other=Stub()
        self.assertEqual(other.target_bitrate,8_000_000)
        self.assertEqual(other._new_codec(1080,1920).profile,'Baseline')
        with self.assertRaises(ValueError):
            e._new_codec(720,1280)

    def test_real_header_required_and_checked_again(self):
        for header in (b'',b'\x67\x42\x00\x2a',b'\x67\x4d\x00\x1f',b'\x67'):
            e=main_encoder(Stub)
            e.sps=header
            with self.assertRaises(ValueError):
                list(e._encode_frame(None,False))
            self.assertEqual(e.main_failures,1)
        e=main_encoder(Stub)
        self.assertEqual(len(list(e._encode_frame(None,True))),2)
        self.assertEqual(e.sequence_headers,1)
        e.sps=b'\x67\x42\x00\x2a'
        with self.assertRaises(ValueError):
            list(e._encode_frame(None,True))


class VerifiedOffers(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.reference=codecs.CODECS['video']
        codecs.CODECS['video']=deepcopy(self.reference)
        self.addCleanup(codecs.CODECS.__setitem__, 'video', self.reference)
        for c in codecs.CODECS['video']:
            if c.mimeType.lower()=='video/h264':
                c.parameters['profile-level-id']=c.parameters['profile-level-id'][:-2]+'2a'
        self.inventory=deepcopy(codecs.CODECS['video'])
        self.conf=RTCConfiguration(iceServers=[])
        offerer=RTCPeerConnection(self.conf)
        try:
            for kind in ('audio','video'):
                offerer.addTransceiver(kind,direction='recvonly')
            sdp=(await offerer.createOffer()).sdp
        finally:
            await offerer.close()
        import re
        sdp=re.sub(r'^(m=video [^\r\n]+)',r'\g<1> 120 121',sdp,flags=re.M)
        self.offer=(sdp+'a=rtpmap:120 H264/90000\r\na=rtcp-fb:120 nack\r\na=rtcp-fb:120 nack pli\r\n'
                    'a=rtcp-fb:120 goog-remb\r\na=fmtp:120 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=4d001f\r\n'
                    'a=rtpmap:121 rtx/90000\r\na=fmtp:121 apt=120\r\n')

    async def call(self,offer,*,ack=True,prepared=True,enabled=True):
        pc=RTCPeerConnection(self.conf)
        prep=MainPreparation(Counter())
        prep.confirmed=ack
        if prepared:
            prep._open=lambda:main_encoder(Stub)
            prep.start(asyncio.create_task)
        stream=Bag(audio=AudioStreamTrack(),video=VideoStreamTrack())
        try:
            await negotiate_media(pc,stream,offer,prep,policy=TransportPolicy(main_trial=enabled))
            tr=next(t for t in pc.getTransceivers() if t.kind=='video')
            local=pc.localDescription.sdp
            self.assertEqual(codecs.CODECS['video'],self.inventory)
            if prep.reason=='bound':
                self.assertEqual([c.payloadType for c in tr._codecs],[120,121])
                self.assertIn('profile-level-id=4d002a',local)
                self.assertIn('a=fmtp:121 apt=120',local)
                self.assertEqual(prep.summary()['target'],6_800_000)
                self.assertEqual(prep.bound().codec.profile,'Main')
                prep.release_unused(tr.sender)
            else:
                self.assertIsNone(prep.bound)
                self.assertNotIn('4d002a',local)
                self.assertIn('42002a',local)
            self.assertIsNone(getattr(tr.sender,prep.SLOT,None))
            return prep.reason
        finally:
            # Let the scheduled ICE task observe the open peer before orderly shutdown.
            await asyncio.sleep(0)
            prep.discard()
            await pc.close()
            stream.audio.stop()
            stream.video.stop()

    async def test_verified_offer_uses_only_one_peer(self):
        self.assertEqual(await self.call(self.offer),'bound')
        self.assertEqual(await self.call(self.offer,ack=False),'client')
        self.assertEqual(await self.call(self.offer,enabled=False),'client')
        self.assertEqual(await self.call(self.offer,prepared=False),'encoder')

    async def test_unsupported_offers_keep_baseline(self):
        for old,new in [('4d001f','64001f'),('4d001f','4d000a'),('a=rtcp-fb:120 nack pli\r\n',''),
                        ('a=fmtp:121 apt=120','a=fmtp:121 apt=122'),
                        ('120 level-asymmetry-allowed=1','120 level-asymmetry-allowed=0'),
                        ('mode=1;profile-level-id=4d001f','mode=0;profile-level-id=4d001f')]:
            with self.subTest(old=old):
                self.assertEqual(await self.call(self.offer.replace(old,new)),'format')


if __name__=='__main__':
    unittest.main()
