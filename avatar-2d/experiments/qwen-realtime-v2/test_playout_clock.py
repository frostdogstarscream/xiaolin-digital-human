import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

from rtc_transport import PlayoutClock, TransportPolicy, VideoPacer


def sender(kind,number,transport):
    return Obj(_ssrc=number,transport=transport,track=Obj(kind=kind),
               _next_encoded_frame=AsyncMock(return_value=Obj(timestamp=0,payloads=[b'x'])))


def packet(ssrc,ts,pt=107):
    return bytes([128,pt,0,0]) + ts.to_bytes(4,'big') + ssrc.to_bytes(4,'big')


class Clocks(unittest.IsolatedAsyncioTestCase):
    def test_only_explicit_isolated_b3_with_slice(self):
        env=dict(AVATAR_RTC_TRIAL='b3', AVATAR_RTC_SLICE='1',AVATAR_RTC_MEDIA_CLOCK='1')
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            def resolve(studio=True,**updates):
                p=TransportPolicy.resolve(bundle_host='',studio=studio,root=root,env={**env,**updates})
                self.assertEqual(p.summary().get('media_clock',False),p.media_clock)
                return p.media_clock
            self.assertFalse(resolve())
            (root/'.validating').touch()
            self.assertTrue(resolve())
            self.assertFalse(resolve(False))
            self.assertFalse(resolve(AVATAR_RTC_TRIAL='smooth'))
            for flag in ('MEDIA_CLOCK','SLICE','RATE_METER','RELAY_START','SMALL',
                         'BUFFER','REPAIR_METER','RELAY_RECOVERY','MAIN','TX_TRACE','YIELD'):
                with self.subTest(flag=flag),self.assertRaises(ValueError):
                    resolve(**{'AVATAR_RTC_'+flag:'0' if flag in ('SLICE','MEDIA_CLOCK') else '1'})
            (root/'activated.json').touch()
            self.assertFalse(resolve())

    def test_wrap_typed_origins_and_cadence(self):
        c=PlayoutClock()
        for name,unit in (('audio',960),('video',1800)):
            for i in range(500):
                c.encoded(name,unit*i)
                c.packet(name,(2**32-10+unit*i)%(2**32))
                if i==4:
                    self.assertEqual(c.snapshot()['clock_'+name+'_phase'],2**24-10)
            self.assertNotIn('clock_'+name+'_phase',c.snapshot())
            self.assertEqual(c.count[name],500)
        self.assertEqual(c.invalid,0)
        c.encoded('audio',500*960+1)
        c.encoded('video',None)
        c.encoded('video',500*1800)
        c.encoded('video',500*1800)
        c.packet('video',123)
        self.assertEqual(c.invalid,4)

    async def test_passthrough_and_detach(self):
        original=AsyncMock(return_value=17)
        dtls=Obj(_send_rtp=original)
        a,v=sender('audio',3,dtls),sender('video',7,dtls)
        before=(a._next_encoded_frame,v._next_encoded_frame)
        pc=Obj(getSenders=lambda:[a,v])
        VideoPacer.install(pc,v,media_clock=True,smooth=True,fine=True,slice_tcp=True)
        pacer=pc.video_pacer
        self.assertEqual(await v._next_encoded_frame(None),before[1].return_value)
        self.assertEqual(await a._next_encoded_frame(None),before[0].return_value)
        for p in (packet(7,23,202),packet(5,12),packet(7,75),packet(7,75),packet(3,32)):
            self.assertEqual(await dtls._send_rtp(p),17)
            original.assert_awaited_with(p)
        self.assertEqual(original.await_count,5)
        row=pacer.snapshot()
        self.assertEqual((row['clock_bound'],row['clock_audio_units'],row['clock_video_units']),(1,1,1))
        self.assertEqual((row['clock_audio_phase'],row['clock_video_phase']),(32,75))
        pacer.detach(pc)
        self.assertIsNotNone(pacer.send)
        self.assertIs(pacer.send,original)
        self.assertIs(dtls._send_rtp,original)
        self.assertIs(a._next_encoded_frame,before[0])
        self.assertIs(v._next_encoded_frame,before[1])
        self.assertFalse(hasattr(pc,'video_pacer'))

    def test_unshared_and_ambiguous_senders_cannot_claim_a_mapping(self):
        for other in ('separate','duplicate','rtx','absent','ambiguous'):
            dtls=Obj(_send_rtp=AsyncMock())
            a,v=sender('audio',3,dtls),sender('video',7,dtls)
            if other=='separate':a.transport=Obj()
            if other=='duplicate':a._ssrc=v._ssrc
            if other=='rtx':v._rtx_ssrc=a._ssrc
            pc=Obj(getSenders=lambda:[v] if other=='absent' else
                   [a,a,v] if other=='ambiguous' else [a,v])
            VideoPacer.install(pc,v,media_clock=True,smooth=True,fine=True,slice_tcp=True)
            self.assertEqual(pc.video_pacer.snapshot()['clock_bound'],0)
            pc.video_pacer.detach(pc)
            VideoPacer.install(pc,v,media_clock=False,smooth=True,fine=True,slice_tcp=True)
            self.assertFalse(any(k.startswith('clock_') for k in pc.video_pacer.snapshot()))
            pc.video_pacer.detach(pc)
