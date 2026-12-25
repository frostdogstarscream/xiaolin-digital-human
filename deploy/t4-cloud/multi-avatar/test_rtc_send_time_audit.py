import hashlib
from pathlib import Path
import tempfile
import unittest
import zipfile

from compare_rtc_trials import verify_switch
from rtc_send_time_audit import MODES, stamps, running_rate, verify_package
from rtc_start_quality import startup
from rtc_trial_dataset import matches_plan


def capture(active=0, window=1, **changes):
    data = dict(window=window, stamp_active=active, stamp_supported=1, stamp_waited=7,
                stamp_measured=4, stamp_changed=4*active, stamp_other_task=1, stamp_missing=1,
                stamp_unstable=1, stamp_total_us=20000, stamp_peak_us=6000,
                stamp_wait_us=19500, pacing_waits=7)
    return {**data, **changes}


def windows(*rates):
    return [dict(window=i, window_ms=1000, video_kbps=n, sent_frames=50, framesReceived=50,
                 framesDecoded=50, max_frame_bytes=20000) for i,n in enumerate(rates, 1)]


class StampChecks(unittest.TestCase):
    def test_for_every_wait_and_multiple_windows(self):
        for active, mode in enumerate(MODES.values()):
            other = capture(active, window=2, stamp_total_us=21500, stamp_peak_us=7800)
            s = stamps([capture(active), other], mode)
            self.assertEqual(s['stamp_result'], 'measured')
            self.assertEqual(s['stamp_changed'], 8*active)
            self.assertEqual(s['stamp_measured'], 8)
            self.assertEqual(s['stamp_waited'], 14)
            self.assertEqual(s['stamp_total_us'], 41500)
            self.assertEqual(s['stamp_peak_us'], 7800)
            self.assertEqual(s['stamp_windows'], 2)
            self.assertEqual(s['stamp_other_task'], 2)

    def test_no_inference_from_empty_or_unobserved_windows(self):
        empty = {k: 0 for k in capture()}
        empty.update(window=1, stamp_supported=1)
        self.assertEqual(stamps([empty], 'observe')['stamp_result'], 'no_measurement')
        self.assertEqual(stamps([], 'observe')['stamp_result'], 'no_windows')
        del empty['stamp_changed']
        self.assertEqual(stamps([empty], 'observe')['stamp_result'], 'missing_counters')
        with self.assertRaises(ValueError):
            stamps([], 'auto')

    def test_negotiation_and_corruption(self):
        for k, v in [('stamp_active', 1), ('stamp_supported', 0), ('window', 2),
                     ('stamp_peak_us', 4500), ('stamp_changed', 1), ('stamp_other_task', True),
                     ('stamp_total_us', 5.0), ('stamp_wait_us', 56000), ('pacing_waits', 8),
                     ('stamp_unstable', -1), ('stamp_missing', 0), ('stamp_measured', 3)]:
            with self.subTest(k=k):
                bad = stamps([capture(**{k:v})], 'observe')
                self.assertNotEqual(bad['stamp_result'], 'measured')
                self.assertEqual(bad['stamp_bad_window'], 1)
        self.assertEqual(stamps([capture(1,stamp_changed=3)], 'pace')['stamp_result'], 'counts')

    def test_run_flag_browser_server_and_plan_must_match(self):
        for arm, mode in MODES.items():
            plan = dict(arm=arm, mode='ordinary', build='b', config='b4rates', rate_meter='1',
                        slice_tcp='1', stamp_mode=mode, tx_trace='0', yield_repeats='0')
            peer = dict(trial='b3', slice_tcp=True, rate_meter=True, send_time=mode)
            w = dict(variant='b4rates', build='b', mode='ordinary', stamp_mode=mode,
                     result=dict(transport=peer), stats=dict(send_time=mode))
            self.assertTrue(matches_plan(w,plan))
            for altered in (dict(w,stamp_mode='auto'), dict(w,stats={'send_time':None}),
                            dict(w,result=dict(transport=dict(peer,send_time='wrong')))):
                self.assertFalse(matches_plan(altered,plan))
            for altered in (dict(plan,stamp_mode=None),dict(plan,arm='C'),dict(plan,rate_meter='0')):
                self.assertFalse(matches_plan(w,altered))
            old = {k:v for k,v in plan.items() if k!='stamp_mode'}
            self.assertFalse(matches_plan(w,old))

    def test_strict_comparison_requires_both_meters(self):
        for active, mode in enumerate(MODES.values()):
            report = stamps([capture(active)], mode)
            r = dict(config='b4rates', run='r', slice_enabled='True', small_enabled='False',
                     pause_enabled='False', pause_vad='600', pause_kiosk='True', pause_barge='False',
                     margin_enabled='False', meter_result='observed', mode='calibrated',
                     rate_start='8000000', rate_open='8000000', rate_payload='1234',
                     rate_first_rtp='1300', rate_errors='0', meter_samples='1', windows='1',
                     **{k: str(v) for k, v in report.items()})
            verify_switch(r, 'send-time', bool(active))
            with self.assertRaises(ValueError):
                verify_switch(r, 'rates', True)
            for k, v in [('stamp_changed','1'), ('stamp_result','counts'), ('stamp_mode',''),
                         ('stamp_waited','2'), ('stamp_measured','0'), ('rate_errors','1'),
                         ('stamp_peak_us','1'), ('stamp_windows','2'), ('meter_samples','0')]:
                with self.assertRaises(ValueError, msg=k):
                    verify_switch(dict(r, **{k: v}), 'send-time', bool(active))

    def test_running_rate_distinguishes_low_start_and_late_dip(self):
        data = windows(7619, 9594, 493, 289, 550, 1100, 1000, 900, 800, 750)
        self.assertEqual(startup(data)['low'], 0)
        r = running_rate(data)
        self.assertEqual((r['runtime_low_windows'], r['runtime_first_low']), (7,3))
        self.assertEqual((r['runtime_longest'], r['runtime_low_runs']), (4,2))
        self.assertEqual((r['runtime_result'], r['runtime_windows']), ('full',8))
        self.assertEqual(r['runtime_kbps'], 735.25)
        data = windows(300, 300, 300, 300, 3500)
        self.assertEqual(startup(data)['low'], 1)
        self.assertEqual(running_rate(data)['runtime_low_runs'], 0)

    def test_weight_and_unknowns(self):
        data = windows(50, 50, 900, 300, 350, 900, 1100)
        data[2]['window_ms'] = 500
        data[4]['window_ms'] = 2100
        r = running_rate(data)
        self.assertEqual(r['runtime_result'], 'partial')
        self.assertEqual(r['runtime_unknown'], 1)
        self.assertEqual(r['runtime_longest'], 2)
        self.assertIsNone(r['runtime_first_low'])
        self.assertEqual(r['runtime_kbps'], 785.71)
        data[1]['window'] = 1
        self.assertEqual(running_rate(data)['runtime_result'], 'order')
        self.assertIsNone(running_rate([])['runtime_kbps'])
        self.assertIsNone(running_rate(windows(2, 2, 300))['runtime_low_runs'])

    def test_frozen_manifest_and_source(self):
        file = 'avatar-2d/experiments/qwen-realtime-v2/rtc_transport.py'
        digest = hashlib.sha256(b'sample').hexdigest()
        manifest = (digest+'  '+file+'\n').encode()
        name = hashlib.sha256(manifest).hexdigest()[:12]
        slot = dict(build=name, transport_sha256=digest)
        with tempfile.TemporaryDirectory() as root:
            for case in ('valid', 'unlisted', 'corrupt'):
                path = Path(root)/'B.zip'
                with zipfile.ZipFile(path, 'w') as z:
                    z.writestr('SHA256SUMS', manifest)
                    z.writestr(file, b'sample' if case!='corrupt' else b'changed')
                    if case=='unlisted':
                        z.writestr('extra', b'extra')
                if case=='valid':
                    self.assertEqual(verify_package(path.parent, [slot]), name)
                    with self.assertRaises(ValueError):
                        verify_package(path.parent, [dict(slot,transport_sha256='wrong')])
                else:
                    with self.assertRaises(ValueError):
                        verify_package(path.parent, [slot])
