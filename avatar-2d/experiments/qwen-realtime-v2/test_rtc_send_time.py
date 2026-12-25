"""Schedule and wire-format checks. Never opens a socket or starts a service."""
import asyncio
from pathlib import Path
from types import SimpleNamespace as Obj
import tempfile
import unittest
from unittest.mock import patch
import weakref

from rtc_transport import TransportPolicy, VideoPacer, PacedSendTime as Stamp


def extension(number=3):
    return Obj(id=number, uri=Stamp.URI)


def packet(stamp=300, *, source=17, ext=None, profile=b'\xbe\xde', payload_type=96):
    if ext is None:
        ext = b'\x32' + stamp.to_bytes(3, 'big')
    assert len(ext) % 4 == 0
    return (bytes([0x90, payload_type])+b'\x20\x43\x12\x34\x56\x78'+source.to_bytes(4, 'big')
            + profile + (len(ext)//4).to_bytes(2, 'big') + ext + b'fake-payload')


def clocked(now, mode='pace', extensions=None):
    s = Stamp(mode, [extension()] if extensions is None else extensions, lambda: now << 14)
    s.task = weakref.ref(asyncio.current_task())
    return s


class SendTimeTests(unittest.IsolatedAsyncioTestCase):
    def test_isolation_and_combinations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def policy(**extra):
                env = dict(AVATAR_RTC_TRIAL='b3', AVATAR_RTC_SLICE='1',
                           AVATAR_RTC_RATE_METER='1', AVATAR_RTC_SEND_TIME='pace')
                return TransportPolicy.resolve(root=root, studio=True, bundle_host=None,
                                               env={**env, **extra})
            self.assertNotIn('send_time', policy().summary())
            (root/'.validating').touch()
            self.assertEqual(policy().summary()['send_time'], 'pace')
            self.assertEqual(policy(AVATAR_RTC_SEND_TIME='observe').send_time, 'observe')
            self.assertNotIn('send_time', policy(AVATAR_RTC_SEND_TIME='').summary())
            for option, value in [('SEND_TIME','any'), ('RATE_METER',''), ('SLICE',''),
                                  ('STATS_TIMEOUT','1'), ('BUFFER','fixed'), ('MAIN','6800'),
                                  ('MEDIA_CLOCK','1'), ('REPAIR_METER','1')]:
                with self.subTest(option=option), self.assertRaises(ValueError):
                    policy(**{'AVATAR_RTC_'+option:value})
            (root/'activated.json').touch()
            self.assertNotIn('send_time', policy().summary())

    async def test_layout_and_rollover(self):
        old = (1 << 24)-100
        stamp = clocked(160)
        for code, ext in ((b'\xbe\xde', b'\x12abc\x32'+old.to_bytes(3, 'big')),
                          (b'\x10\x00', b'\x01\x01a\x03\x03'+old.to_bytes(3, 'big'))):
            raw = packet(ext=ext, profile=code)
            raw = b'\x91'+raw[1:12]+b'csrc'+raw[12:]
            out = stamp.after_wait(raw, .001)
            pos = raw.index(old.to_bytes(3, 'big'))
            self.assertEqual(out, raw[:pos]+b'\0\0\xa0'+raw[pos+3:])
        stats = stamp.snapshot()
        self.assertEqual((stats['stamp_changed'], stats['stamp_measured']), (2, 2))
        self.assertEqual(stamp.snapshot()['stamp_waited'], 0)

    async def test_never_invents_or_reorders_extensions(self):
        for ids in ([], [extension(0)], [extension(True)], [extension(256)],
                    [extension(), extension(4)], [extension(), Obj(id=3, uri='other')]):
            meter = clocked(560, extensions=ids)
            p = packet()
            self.assertIs(meter.after_wait(p, .001), p)
            self.assertEqual(meter.snapshot()['stamp_supported'], 0)
        for p in (b'', b'\x90'*12, packet(profile=b'ab'), packet(payload_type=200),
                  packet(ext=b'\x00\x00\x00\x32'), packet(ext=b'\x32abc\x32xyz'),
                  packet(ext=b'\x31ab\x00'), packet(ext=b'\x42xyz'), packet(ext=b'\x00\x00\x00\xf0'),
                  packet(ext=b'\x32abc\x1fXYZ'), packet(profile=b'\x10\0', ext=b'\x00\x00\x00\x03'),
                  packet()[:20], b'\x80'+packet()[1:], b'\x9f'+packet()[1:]):
            meter = clocked(560)
            self.assertIs(meter.after_wait(p, .001), p)
            self.assertEqual(meter.snapshot()['stamp_missing'], 1)

    async def test_other_tasks_and_out_of_clock_packets(self):
        raw = packet()
        meter = clocked(560)
        async def repeat():
            return meter.after_wait(raw, .001)
        self.assertIs(await asyncio.create_task(repeat()), raw)
        self.assertEqual(meter.snapshot()['stamp_other_task'], 1)
        for now, elapsed in [(290, .001), (560, .045), (20000, .075), (300, .001),
                             (560, float('nan'))]:
            meter = clocked(now)
            self.assertIs(meter.after_wait(raw, elapsed), raw)
            self.assertEqual(meter.snapshot()['stamp_unstable'], 1)
        meter.ntp = lambda: None
        self.assertIs(meter.after_wait(raw, .001), raw)

    async def test_observer_identity_and_ineligible_packets(self):
        p = packet()
        meter = clocked(560, 'observe')
        self.assertIs(meter.after_wait(p, .001), p)
        self.assertEqual(meter.snapshot()['stamp_changed'], 0)
        sent = []
        async def sink(raw):
            sent.append(raw)
        pacer = VideoPacer(sink, 17, enabled=True, smooth=True)
        pacer.packet_count = 30
        pacer.send_time = clocked(560)
        for item in (packet(source=18), packet(source=19), packet(payload_type=201), p):
            await pacer(item)
            self.assertIs(sent[-1], item)
        self.assertEqual(pacer.snapshot()['stamp_waited'], 0)

    async def test_aiortc_sender_uses_the_paced_time_only_for_waited_video(self):
        try:
            import aiortc
            from aiortc import RTCRtpSender, VideoStreamTrack
            from aiortc.codecs.h264 import H264Encoder
            from aiortc.mediastreams import MediaStreamError
            from aiortc.rtp import RtpPacket
            from aiortc.rtcrtpparameters import RTCRtpParameters
            from aiortc.rtcrtpsender import RTCEncodedFrame
            from av import VideoFrame
            from fractions import Fraction
        except ImportError as exc:
            self.skipTest(str(exc))
        if aiortc.__version__ != '1.14.0':
            self.skipTest('Pinned sender integration requires aiortc 1.14.0')
        # The same pre-encoded synthetic frame is the input to each sender.
        import random
        rng = random.Random(17)
        frame = VideoFrame(384, 320, 'yuv420p')
        for plane in frame.planes:
            plane.update(rng.randbytes(plane.buffer_size))
        frame.time_base, frame.pts = Fraction(1, 50), 5
        payloads, pts = H264Encoder().encode(frame, force_keyframe=True)
        self.assertGreaterEqual(len(payloads), 10)

        async def exercise(mode):
            sent, times = [], []
            now = 0.0
            def ntp():
                return (1234567 + round(now * Stamp.TICKS)) << 14
            async def sleep(delay):
                nonlocal now
                now += delay
            async def sink(data):
                sent.append(data)
                times.append((ntp() >> 14) & Stamp.MASK)
            transport = Obj(state='connected', _send_rtp=sink)
            sender = RTCRtpSender(VideoStreamTrack(), transport)
            sender._ssrc = 17
            extensions = [extension(), Obj(uri='urn:ietf:params:rtp-hdrext:sdes:mid', id=1)]
            mapping = sender._RTCRtpSender__rtp_header_extensions_map
            mapping.configure(RTCRtpParameters(headerExtensions=extensions))
            sender._RTCRtpSender__mid = 'video'
            queue = [RTCEncodedFrame(payloads, pts, None)]
            async def encode(codec):
                if queue:
                    return queue.pop()
                raise MediaStreamError()
            sender._next_encoded_frame = encode
            pc = Obj()
            with (patch('aiortc.clock.current_ntp_time', ntp),
                  patch('aiortc.rtcrtpsender.random_sequence_number', return_value=100),
                  patch('aiortc.rtcrtpsender.random32', return_value=99)):
                VideoPacer.install(pc, sender, smooth=True, fine=True, slice_tcp=True,
                                   rate_meter=True, send_time=mode, extensions=extensions)
                pacer = pc.video_pacer
                pacer.clock = lambda: now
                pacer.sleep = sleep
                await sender._run_rtp(Obj(payloadType=96))
                stats = pacer.snapshot()
                hist = sender._RTCRtpSender__rtp_history
                self.assertEqual(len(sent), len(payloads))
                for index, data in enumerate(sent):
                    parsed = RtpPacket.parse(data, mapping)
                    self.assertEqual(parsed.payload, payloads[index])
                    self.assertEqual(parsed.sequence_number, 100+index)
                    self.assertEqual(parsed.timestamp, pts+99)
                    self.assertEqual(parsed.extensions.mid, 'video')
                    if mode == 'pace':
                        self.assertEqual(parsed.extensions.abs_send_time, times[index])
                saved = sorted((p.sequence_number, p.extensions.abs_send_time) for p in hist.values())
                pacer.detach(pc)
                self.assertIs(transport._send_rtp, sink)
                return sent, stats, saved
        original, base, history = await exercise('')
        measured, control, saved = await exercise('observe')
        revised, candidate, old = await exercise('pace')
        self.assertNotIn('stamp_active', base)
        self.assertEqual((measured, saved), (original, history))
        self.assertEqual(old, history)
        self.assertEqual(control['stamp_changed'], 0)
        count = candidate['stamp_changed']
        self.assertGreater(count, 0)
        self.assertEqual(count, candidate['pacing_waits'])
        self.assertEqual(count, control['stamp_measured'])
        self.assertEqual(count, sum(x != y for x, y in zip(original, revised)))
        loc = clocked(0)
        for x, y in zip(original, revised):
            i = loc.offset(x)
            self.assertEqual(x[:i]+x[i+3:], y[:i]+y[i+3:])


if __name__ == '__main__':
    unittest.main()
