"""Verify the ABBA host driver cleans only its own pre-cutover marker."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from contextlib import nullcontext

import validate_idle_encoder as driver


class FakeHealth:
    def __init__(self, states):
        self.states=iter(states)

    def open(self, *args, **kwargs):
        import io
        import json
        state=next(self.states)
        return io.StringIO(json.dumps(dict(release_id='unit',status='ready',provider_connected=False,
                                           wake_listening=False,rtc_state=state)))


class NetworkTrialTests(unittest.TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.marker=self.root/'.validating'
        self.record=dict(release_id='unit',port=8775,xiaolin_only=True,release=str(self.root))

    def run_trial(self,states,voice=False):
        with patch.object(driver,'guard') as guard,patch.object(driver,'signal'), \
                patch.object(driver.urllib.request,'build_opener',return_value=FakeHealth(states)), \
                patch.object(driver.time,'sleep'),patch('builtins.print'):
            guard.read.return_value=self.record
            guard.locked.return_value=nullcontext()
            guard.active.return_value=({},8777,{})
            driver.run('unit',voice=voice)

    def test_voice_arms_each_connection_and_returns_idle(self):
        def states():
            yield 'absent'
            for group in 'ABBA':
                yield 'absent'
                self.assertEqual(self.marker.read_bytes(), b'network-idr' if group=='B' else b'network-voice')
                yield 'connected'
                yield 'absent'
            yield 'absent'
        self.run_trial(states(),voice=True)
        self.assertFalse(self.marker.exists())

    def test_run_and_cleanup(self):
        self.run_trial(['absent']+4*['absent','connected','absent']+['absent'])
        self.assertFalse(self.marker.exists())

    def test_failed_b_releases_marker(self):
        with self.assertRaises(StopIteration):
            self.run_trial(['absent','absent','connected','absent','absent','connected'])
        self.assertFalse(self.marker.exists())

    def test_quality_and_endpoint_arms(self):
        presets=driver.verification_marker
        self.assertEqual(presets('A',True,'bounded'),b'network-idr-1800')
        self.assertEqual(presets('B',True,'bounded'),b'network-bounded')
        for kbps in ('1500','1800','2200'):
            self.assertEqual(presets('A',True,kbps),b'network-idr')
            self.assertEqual(presets('B',True,kbps),('network-idr-'+kbps).encode('ascii'))
        for mode in 'AB':
            self.assertEqual(presets(mode,True,'endpoint-1800'),b'network-idr-1800')
        with self.assertRaises(ValueError):
            presets('A',False,'endpoint-1800')
        with self.assertRaises(ValueError):
            presets('B',True,'invalid')

    def test_never_overwrite_foreign_marker_or_run_activated(self):
        self.marker.write_bytes(b'control')
        with self.assertRaises(AssertionError):
            self.run_trial(['absent'])
        self.assertEqual(self.marker.read_bytes(),b'control')
        self.marker.unlink()
        (self.root/'activated.json').touch()
        with self.assertRaises(AssertionError):
            self.run_trial(['absent'])
        self.assertFalse(self.marker.exists())
