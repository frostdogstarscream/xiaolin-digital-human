"""Test the owner handshake with disposable workers and no GPU or sockets."""
from io import BytesIO
from pathlib import Path
import subprocess
import sys
from unittest import TestCase, skipUnless
from unittest.mock import patch

from rtc_lab_guard import Milestones, capture, progress

HERE = Path(__file__).resolve().parent


class MarkerTests(TestCase):
    def test_narrow_fields(self):
        stream = BytesIO()
        state = Milestones(stream, iter([12., 12., 12.125, 12.6]).__next__)
        state['capture'] = dict(text='private')
        state['offer'] = 'private'
        state['stage'] = 'offer'
        state['sample'] = 19
        state['stage'] = 'media'
        events, noise = progress(stream.getvalue())
        self.assertEqual(noise, 0)
        self.assertNotIn(b'private', stream.getvalue())
        self.assertEqual(events, [
            dict(stage='boot', sample=-1, elapsed_ms=0),
            dict(stage='offer', sample=-1, elapsed_ms=125),
            dict(stage='media', sample=19, elapsed_ms=600)])

    def test_do_not_echo_noise(self):
        good = b'rtc-progress boot -1 0\r\nrtc-progress route 6 1021\n'
        bad = (b'rtc-progress unknown 7 1700\nrtc-progress media 7 513\n'
               b'rtc-progress media 5 1100\nrtc-progress boot -1 0\n'
               b'private\n\xffrtc-progress written 8 3000\nrtc-progress offer 8 9001')
        rows, noise = progress(good+bad)
        self.assertEqual(len(rows), 2)
        self.assertEqual(noise, len(bad))
        self.assertNotIn('private', str(rows))
        self.assertEqual(progress(b'rtc-progress written 6 6000\n')[0], [])

    def test_reject_invalid_fields_or_platform(self):
        state = Milestones(BytesIO())
        with self.assertRaises(ValueError):
            state['stage'] = 'untrusted'
        for invalid in (True, '42', 1000, -2, 1.5):
            state['sample'] = invalid
            with self.assertRaises(ValueError):
                state['stage'] = 'route'
        for timeout in (-1, 0, 181):
            with self.assertRaises(ValueError):
                capture([], cwd=HERE, timeout=timeout)
        with patch.object(sys, 'platform', 'other'), self.assertRaises(ValueError):
            capture([], cwd=HERE)

    def test_limit_records_and_count_extras(self):
        blob = b'rtc-progress boot -1 0\n'+b'rtc-progress route 2 10\n'*520
        events, n = progress(blob)
        self.assertEqual(len(events), 512)
        self.assertEqual(n, 9*len(b'rtc-progress route 2 10\n'))


@skipUnless(sys.platform == 'win32', 'Windows job lifetime')
class LifetimeTests(TestCase):
    prefix = "from rtc_lab_guard import start; d=start(); import sys, time, subprocess; "

    def worker(self, body, timeout=5):
        return capture([sys.executable, '-B', '-c', self.prefix+body], cwd=HERE, timeout=timeout)

    def test_success(self):
        row = self.worker("print('{}');d['stage']='written'")
        self.assertEqual(row['data'], {})
        self.assertEqual(row['rc'], 0)
        self.assertEqual([m['stage'] for m in row['milestones']], ['boot', 'written'])

    def test_timeout_keeps_stage_and_closes_descendant_pipes(self):
        # The synthetic grandchild holds both output pipes. It should never
        # reach its final print, even after its parent is gone.
        row = self.worker(
            "p=subprocess.Popen([sys.executable, '-B', '-c', "
            "\"import time;time.sleep(15);print('orphan')\"], "
            "stdout=sys.stdout, stderr=sys.stderr); "
            "d['sample']=8;d['stage']='route';print('{}',flush=True);time.sleep(15)", 1.5)
        self.assertEqual(row['rc'], 124)
        self.assertEqual(row['data'], dict(stage='watchdog'))
        self.assertEqual(row['milestones'][-1]['sample'], 8)
        self.assertEqual(row['milestones'][-1]['stage'], 'route')

    def test_reject_unconfirmed_and_noisy_workers(self):
        self.assertEqual(self.worker("print('{}')")['data']['stage'], 'unconfirmed_exit')
        noisy = self.worker("print('{}');print('private',file=sys.stderr);d['stage']='written'")
        self.assertNotIn('private', str(noisy))
        self.assertGreater(noisy['stderr'], 0)
        self.assertNotEqual(noisy['rc'], 0)
        self.assertEqual(self.worker("print('[]')")['data']['stage'], 'invalid_output')

    def test_setup_error_reaps_only_waiting_child(self):
        with patch('rtc_lab_guard._trial_job', side_effect=OSError('not attached')):
            with self.assertRaises(OSError):
                self.worker("time.sleep(10)")

    def test_no_handshake_no_work(self):
        result = subprocess.run([sys.executable, '-B', '-c', self.prefix+"print('should not execute')"],
                                input=b'0', cwd=HERE, capture_output=True, timeout=5,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(result.stdout)
