"""A low-rate review flag must never become playout control or survive its peer."""
import gc
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
import weakref

from performance_monitor import PerformanceMonitor, RateExposure
from rtc_transport import TransportPolicy, VideoPacer


def window(rate=720):
    return dict(window_ms=1000, video_kbps=rate, freezeCount=0, framesReceived=50,
                framesDecoded=50, sent_frames=50, max_frame_bytes=4100)


class Peer:
    connectionState = 'connected'

    def __init__(self):
        self.video_pacer = Mock(spec=VideoPacer)
        self.video_pacer.snapshot.return_value = dict(sent_frames=50, max_frame_bytes=4100)
        self.video_pacer.tx = False


class TestRateExposure(unittest.TestCase):
    def setUp(self):
        self.pc = Peer()
        self.monitor = PerformanceMonitor('unused')
        clock = patch('performance_monitor.time.monotonic', side_effect=range(10, 300))
        records = patch('performance_monitor.enqueue')
        self.queue = records.start()
        clock.start()
        self.addCleanup(clock.stop)
        self.addCleanup(records.stop)

    def send(self, count, *, opt=True, trial=True, pc=None):
        for _ in range(count):
            self.monitor.observe(window(), validation=trial, pc=pc or self.pc, rate_exposure=opt)

    def test_gated_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = dict(AVATAR_RTC_TRIAL='b3', AVATAR_RTC_SLICE='1',
                       AVATAR_RTC_RATE_METER='1', AVATAR_RTC_RATE_EXPOSURE='1')

            def policy(studio=True):
                return TransportPolicy.resolve(studio=studio, bundle_host=None, env=env, root=root)

            self.assertFalse(policy().rate_exposure)
            (root / '.validating').touch()
            self.assertFalse(policy(False).rate_exposure)
            self.assertTrue(policy().summary()['rate_exposure'])
            env.pop('AVATAR_RTC_RATE_EXPOSURE')
            self.assertFalse(policy().rate_exposure)
            for opt, meter in [('yes', '1'), ('1', '')]:
                env.update(AVATAR_RTC_RATE_EXPOSURE=opt, AVATAR_RTC_RATE_METER=meter)
                with self.assertRaises(ValueError):
                    policy()
            (root / 'activated.json').touch()
            self.assertFalse(policy().rate_exposure)

    def test_nothing_visible_by_default(self):
        self.send(4, opt=False)
        self.send(4, trial=False)
        self.send(4, opt=1)
        self.assertIsNone(self.monitor.exposure)
        self.assertNotIn('rate_exposure', self.monitor.summary())
        self.assertTrue(all('rate_exposure' not in c.args[1] for c in self.queue.call_args_list))

    def test_emit_only_on_boundaries_and_clear_when_disabled(self):
        self.send(9)
        self.assertEqual([c.args[1]['rate_exposure']['block'] for c in self.queue.call_args_list
                          if 'rate_exposure' in c.args[1]], [1, 2])
        self.assertEqual(self.monitor.summary()['rate_exposure']['low_smooth'], 1)
        self.assertEqual(len(self.monitor.exposure.pending), 1)
        self.assertTrue(all('rate_exposure' not in r for r in self.monitor.windows))
        self.send(1, opt=False)
        self.assertNotIn('rate_exposure', self.monitor.summary())
        self.assertEqual(self.pc.video_pacer.observe_path.call_count, 10)
        self.assertEqual(self.pc.video_pacer.snapshot.call_count, 10)

    def test_pacer_evidence_never_accepted_from_client(self):
        self.pc.video_pacer = None
        self.send(4)
        self.assertEqual(self.monitor.summary()['rate_exposure'], dict(block=1, valid=0))
        self.assertNotIn('sent_frames', self.monitor.windows[-1])

    def test_replacement_and_shutdown_drop_prior_evidence(self):
        self.send(7)
        new = Peer()
        self.send(1, pc=new)
        self.assertNotIn('rate_exposure', self.monitor.summary())
        self.assertEqual(len(self.monitor.exposure.pending), 1)
        self.send(3, pc=new)
        self.assertEqual(self.monitor.summary()['rate_exposure']['block'], 1)
        self.monitor.close()
        self.assertIsNone(self.monitor.exposure)
        self.assertNotIn('rate_exposure', self.monitor.summary())

    def test_does_not_extend_peer_lifetime(self):
        owner = Peer()
        ref = weakref.ref(owner)
        self.send(4, pc=owner)
        del owner
        gc.collect()
        self.assertIsNone(ref())
        self.assertNotIn('rate_exposure', self.monitor.summary())

    def test_missing_counter_or_invalid_sender(self):
        observer = RateExposure(self.pc)
        for bad in (dict(freezeCount=None), dict(max_frame_bytes=0)):
            for _ in range(3):
                self.assertIsNone(observer.observe(window()))
            info = observer.observe(dict(window(), **bad))
            self.assertNotIn('low_smooth', info)
            self.assertEqual(info['valid'], int('freezeCount' in bad))

    def test_strict_weighted_boundary(self):
        observer = RateExposure(self.pc)
        for duration, expected in [(1000, 0), (999, 1)]:
            for _ in range(3):
                observer.observe(window(900))
            info = observer.observe(dict(window(1700), window_ms=duration))
            self.assertEqual(info['low'], expected)
