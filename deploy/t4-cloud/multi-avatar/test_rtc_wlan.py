import ctypes
import unittest
from unittest.mock import Mock, patch

from rtc_wlan_audit import radio_timing, association, usable
from rtc_wlan_probe import NoticeHeader, RadioWitness, NOTICE_MAX


class PassiveWlanTests(unittest.TestCase):
    def setUp(self):
        self.trace = dict(begin=[50000, 800],end=[61000,11800],
                          events=[[56000,6800,26]],overflow=False,callback_error=False)
        self.device = dict(samples=[[50100,50101],[60900,60901]])
        self.clock = dict(offset_ms=250,uncertainty_ms=100)

    def test_callback_drops_other_interfaces_and_keeps_only_relative_codes(self):
        witness = RadioWitness()
        witness.interface = bytes(range(16))
        witness.active = True
        self.assertEqual(ctypes.sizeof(NoticeHeader),24)
        header = NoticeHeader()
        with patch("rtc_wlan_probe.notice_time",return_value=[56000,6800]):
            for source, code, match in ((8,26,False),(16,26,True),(8,1011,True),(8,26,True)):
                header.source,header.code = source,code
                header.interface[:] = witness.interface if match else b'0'*16
                witness._notification(ctypes.pointer(header),None)
            self.assertEqual(witness.events,[[56000,6800,26]])
            self.assertFalse(witness.failed)
            for _ in range(NOTICE_MAX):
                witness._notification(ctypes.pointer(header),None)
        self.assertEqual(len(witness.events),NOTICE_MAX)
        self.assertTrue(witness.truncated)

    def test_callback_is_inactive_before_unregister_and_always_closed(self):
        witness=RadioWitness()
        witness.active=True
        witness._register=Mock(return_value=12)
        witness._close=Mock(return_value=0)
        with self.assertRaises(OSError):
            witness.result()
        witness._close.assert_called_once()
        self.assertFalse(witness.active)
        with self.assertRaises(ValueError):
            witness.result()

    def test_clock_summary_requires_both_time_and_number_coverage(self):
        total=dict(page_ms=12000, measured_ms=10800, samples=241,valid=216,median_interval_ms=50)
        self.assertTrue(usable(total))
        for arg in (dict(valid=215),dict(measured_ms=10799),dict(median_interval_ms=None),
                    dict(median_interval_ms=61),dict(page_ms=9999)):
            self.assertFalse(usable(dict(total,**arg)))

    def test_timing_coverage_and_bounds(self):
        self.assertEqual(radio_timing(self.trace,self.device),
                         [dict(elapsed_ms=6000,code=26,kind='scan_list_refresh')])
        for args in (dict(begin=[50101,901]),dict(end=[61000,11783]),
                     dict(events=[[56000,6800,0]]),dict(events=[[56000,6817,7]]),
                     dict(events=[[56000,6800,7],[55999,6799,7]]),dict(events=[[62000,12800,8]]),
                     dict(events=[[56000,6800,7,"extra"]]),dict(overflow=True),dict(callback_error=True),
                     dict(extra=[]),dict(events=[[56000,6800,True]])):
            with self.assertRaises(ValueError):
                radio_timing(dict(self.trace,**args),self.device)

    def test_no_notices_or_border_uncertainty_never_claimed_as_coincidence(self):
        def window(t,k=1):
            return dict(time_ms=50250+t,window=t,route_id=k,window_ms=1000,
                        audio_lost=0,video_lost=100,freezeCount=0)
        windows=[window(t) for t in (1099,1500,1999,2100,6000,6900,6901)]+[window(6000,3)]
        windows.append(dict(window(6000),video_lost=None))
        events=radio_timing(self.trace,self.device)
        found=association(self.trace,events,windows,self.clock)
        self.assertEqual([s['group'] for s in found],['other','uncertain','near','near','near'])
        self.assertEqual([s['nearest_delta_ms'] for s in found],[-4500,-4001,-3900,0,900])
        self.assertEqual(association(self.trace,[],windows,self.clock)[1]['group'],'no_notices')
        self.assertEqual(association(self.trace,[dict(code=10)],windows,self.clock)[1]['group'],'no_notices')
        with self.assertRaises(ValueError):
            association(self.trace,events,windows,dict(self.clock,uncertainty_ms=201))
