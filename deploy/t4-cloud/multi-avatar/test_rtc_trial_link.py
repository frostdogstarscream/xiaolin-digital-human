import unittest

from rtc_trial_link import Downlink
from rtc_trial_trace import frame_rows, incidents, media_delta, network_summary, selected_relay


class TrialLinkTests(unittest.TestCase):
    def test_fixed_deadlines_rate_and_no_catchup_burst(self):
        profile = Downlink(0)
        self.assertEqual(profile.schedule(0, 75000), .1)
        self.assertEqual(profile.schedule(.01, 75000), .2)
        self.assertAlmostEqual(profile.schedule(6, 75000), 6.4)
        self.assertAlmostEqual(profile.schedule(6.1, 75000), 6.5)
        self.assertAlmostEqual(profile.schedule(21, 75000), 21.4)
        self.assertEqual(profile.pauses, 2)
        self.assertEqual(profile.size, 375000)
        for opts in [dict(period=0), dict(stall=-1), dict(mbps=0)]:
            with self.assertRaises(ValueError):
                Downlink(0, **opts)

    def test_profile_components_and_matching_composite(self):
        rate, stall, both = (Downlink.for_profile(0, name)
                             for name in ('rate_only', 'stall_only', 'weak'))
        for now in (0., 5., 6., 7., 12.):
            delay = .30 if now in (6., 12.) else 0.
            self.assertAlmostEqual(stall.schedule(now, 75000), now + delay)
            self.assertAlmostEqual(rate.schedule(now, 75000), now + .1)
            self.assertAlmostEqual(both.schedule(now, 75000), now + delay + .1)
        self.assertEqual([rate.pauses, stall.pauses, both.pauses], [0, 2, 2])
        with self.assertRaises(ValueError):
            Downlink.for_profile(0, 'other')

    def test_timer_credit_never_prepays_bytes_or_erases_a_stall(self):
        link = Downlink(0)
        self.assertAlmostEqual(link.schedule(0,7500), .010)
        self.assertAlmostEqual(link.schedule(.017,7500,timer_credit=.007), .020)
        self.assertAlmostEqual(link.schedule(.04,7500,timer_credit=5.), .034)
        self.assertAlmostEqual(link.schedule(.6,7500), .61)
        self.assertAlmostEqual(link.schedule(6.,7500,timer_credit=.016), 6.31)
        self.assertEqual(link.pauses, 1)

    def test_receiver_skips_and_peer_change_are_not_loss(self):
        frames = list(frame_rows([[1, 10, 4, 2, 12], [4, 50, 44, 2, 54],
                                   [1, 700, None, 5, 709], [2, 720, None, 7, 725]]))
        self.assertEqual(frames[1]['skipped'], 2)
        self.assertEqual(frames[1]['receive_gap_ms'], 40)
        self.assertNotIn('present_gap_ms', frames[2])
        self.assertNotIn('receive_gap_ms', frames[3])

    def test_queue_selection_requires_matching_session_port_and_time(self):
        samples = [dict(key=k, ms=t, udp={'10012':[2048, 7], '10013':[90, 42]})
                   for k in ['x','y'] for t in (100, 400, 600)]
        rows = selected_relay(samples, 'x', 10012, 200, 500)
        self.assertEqual(rows, [dict(ms=400, relay_rx_bytes=2048, kernel_drops=7)])
        self.assertFalse(selected_relay(samples, 'x', None, 0, 700))
        self.assertIsNone(network_summary([], [])['kernel_drops_peak'])
        self.assertEqual(network_summary([], rows)['kernel_drops_peak'], 7)

    def test_overlapping_log_retains_each_window_once(self):
        self.assertEqual(media_delta([1,2,3], [1,2]), [3])
        self.assertEqual(media_delta([2,3,4], [1,2,3]), [4])
        with self.assertRaises(ValueError):
            media_delta([8,9], [1,2,3])

    def test_send_incidents_keep_transport_errors_separate(self):
        rows = list(incidents([dict(tx_audio_completed=50, tx_video_pending=1),
                               dict(tx_video_gaps=3, tx_audio_errors=1, tx_rtx_late=1)]))
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['reasons'],'tx_audio_errors|tx_video_gaps|tx_rtx_late')

    def test_archived_windows_keep_original_index_and_recompute_reasons(self):
        rows = list(incidents([dict(window=27, reasons='old', tx_audio_errors=1)]))
        self.assertEqual(rows, [dict(window=27, reasons='tx_audio_errors', tx_audio_errors=1)])

    def test_separate_frames_from_network_and_audio_faults(self):
        rows = list(incidents([dict(framesDecoded=50),dict(freezeCount=1, audio_lost=1),
                               dict(receive_gap_ms=150, framesDecoded=0)]))
        self.assertEqual(rows[0]['window'], 2)
        self.assertEqual(rows[0]['reasons'], 'freezeCount|audio_lost')
        self.assertEqual(rows[1]['reasons'], 'decode_stall|reception')

    def test_socket_samples_exclude_old_or_ambiguous_tcp_flows(self):
        from rtc_trial_sampler import TurnSampler, tcp_counters, udp_counters
        from unittest.mock import patch
        raw = '0 1400 x:6478 y:9999 ino:1234 sk:a\n  cubic rtt:45.3/1 bytes_sent:9000 notsent:10'
        self.assertEqual(tcp_counters(raw),
                         {'1234':dict(queue=1400,rtt=45.3,bytes_sent=9000,notsent=10)})
        data='header\na 0000:2711 ip 07 0000:0900 00 99 4\nb 0000:2712 ip 07 0000:0400 00 99 0'
        self.assertEqual(udp_counters(data,10001,10001), {10001:[2304,4]})
        with patch.object(TurnSampler, 'connections') as get, patch('pathlib.Path.read_text', return_value=data):
            get.side_effect = [{'old':{}}, {'old':{},'new':{'queue':90}},
                               {'new':{},'other':{}}, {'new':{}}]
            sampler=TurnSampler(6478,10000,10049)
            self.assertEqual(sampler.sample(4)['tcp']['queue'],90)
            self.assertNotIn('tcp',sampler.sample(5))
            self.assertEqual(sampler.sample(9)['tcp']['since'],4)

    def test_turn_interleaving_partial_frames_padding_and_rollover(self):
        from rtc_trial_sequences import TurnFrames
        reader = TurnFrames()

        def frame(seq, ssrc):
            return (bytes.fromhex('4001000d8060') + seq.to_bytes(2,'big') + bytes(4) +
                    ssrc.to_bytes(4,'big') + b'x' + bytes(3))

        wire = (bytes(20) + frame(65535, 7) + frame(0, 7) + frame(2, 7) +
                frame(32, 19) + frame(1, 7) + frame(3, 7) +
                bytes.fromhex('4001000c80c8') + bytes(10))
        for i in range(0, len(wire), 3):
            reader.feed(wire[i:i+3])
        self.assertEqual(reader.other, 2)
        self.assertEqual(reader.snapshot(), [
            dict(packets=5,missing=1,late=1,size=65),
            dict(packets=1,missing=0,late=0,size=13)])
        with self.assertRaises(ValueError):
            reader.feed(bytes.fromhex('ff000000'))


class TimerTests(unittest.IsolatedAsyncioTestCase):
    async def test_small_blocks_carry_only_unused_wait_credit(self):
        from rtc_trial_link import wait_until
        from unittest.mock import patch
        link = Downlink(0)
        due = link.schedule(0,3750)
        with patch('rtc_trial_link.time.perf_counter',side_effect=[0.,.015]):
            credit = await wait_until(due, 0.)
        self.assertAlmostEqual(credit, .010)
        for target in (.010,.015,.020):
            due = link.schedule(.015,3750,timer_credit=credit)
            self.assertAlmostEqual(due,target)
            if target < .020:
                credit = await wait_until(due,.015)
        self.assertAlmostEqual(link.schedule(1.,3750),1.005)
