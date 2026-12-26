import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

import rtc_standby_gaps as gaps


def stream():
    rows = [[n+1, 100+40*n, 95+40*n, 2, 110+40*n] for n in range(301)]
    return rows, [dict(frameMs=100, questionsMs=12100, selected='prflx')]


class StandbyDetails(unittest.TestCase):
    def test_missing_callback_separate_from_adjacent_receive_delay(self):
        rows, peers = stream()
        del rows[41:46]
        self.assertEqual(gaps.intervals(rows, peers), [
            dict(n=1, segment='single', category='callbacks', from_route='direct', to_route='direct',
                 start_ms=1600, end_ms=1840, gap_ms=240, presented_delta=6, receive_delta_ms=240,
                 start_decode_ms=2, end_decode_ms=2, expected_display_delta_ms=240)])
        for i in range(41, len(rows)):
            rows[i][0] -= 5
        result = gaps.intervals(rows, peers)[0]
        self.assertEqual((result['category'], result['presented_delta']), ('long_rx', 1))
        rows[41][2] = rows[40][2] + 55
        self.assertEqual(gaps.intervals(rows, peers)[0]['category'], 'short_rx')
        for rx in (-1, None, True, 'time', rows[40][2]-1):
            rows[41][2] = rx
            rows[41][3] = 'text'
            result = gaps.intervals(rows, peers)[0]
            self.assertEqual(result['category'], 'unknown_rx')
            self.assertIsNone(result['end_decode_ms'])

    def test_peer_reset_excludes_crossing_counters_even_on_same_route(self):
        rows, _ = stream()
        peers = [dict(frameMs=100, selected='tcp', closedMs=4100),
                 dict(frameMs=5100, selected='tcp', questionsMs=12100)]
        for i in range(125, len(rows)):
            rows[i][0] -= 125
        del rows[201:205], rows[101:125], rows[41:45]
        a, b, c = gaps.intervals(rows, peers)
        self.assertEqual([a['segment'], b['segment'], c['segment']], ['old', 'switch', 'new'])
        self.assertEqual(b['gap_ms'], 1000)
        self.assertNotIn('receive_delta_ms', b)
        self.assertNotIn('presented_delta', b)
        self.assertEqual(b['from_route'], 'tcp')
        self.assertEqual(b['to_route'], 'tcp')

    def test_unresolved_transition_never_guesses_side_or_source(self):
        rows, _ = stream()
        peers = [dict(frameMs=100, selected='prflx', closedMs=4100),
                 dict(frameMs=4180, selected='udp', questionsMs=12100)]
        del rows[31:36]
        result = gaps.intervals(rows, peers)[0]
        self.assertEqual(result['category'], 'unresolved')
        self.assertNotIn('from_route', result)
        self.assertNotIn('presented_delta', result)

    def test_final_counters_are_signed_or_missing_but_never_contain_labels(self):
        report = {'audio': {'packetsReceived': 0}, 'video': {'packetsLost': -3, 'address': 'invalid'}}
        counters = gaps.final_counters(report)
        self.assertNotIn('invalid', counters.values())
        self.assertEqual(counters['last_video_packetsLost'], -3)
        self.assertEqual(counters['last_audio_packetsReceived'], 0)
        self.assertIsNone(counters['last_audio_packetsLost'])
        for bad in (True, -1, 'none', 3.25):
            report['audio']['concealedSamples'] = bad
            with self.assertRaises(ValueError):
                gaps.final_counters(report)

    def test_unknown_route_is_not_public_and_clock_reversal_fails_review(self):
        rows, peers = stream()
        peers[0]['selected'] = 'not a route'
        with self.assertRaises(ValueError):
            gaps.intervals(rows, peers)
        rows, peers = stream()
        rows[25][1] = 3
        with self.assertRaises(ValueError):
            gaps.intervals(rows, peers)

    def test_unmeasured_slot_keeps_its_row_and_no_zero_or_fabricated_event(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)/'extra'
            with patch.object(gaps, 'review', return_value=[(dict(slot='RN00', gate='review'), [])]):
                gaps.export(None, None, folder)
                with self.assertRaises(FileExistsError):
                    gaps.export(None, None, folder)
            with (folder/'sessions.csv').open(encoding='utf8') as stream:
                row, = gaps.csv.DictReader(stream)
                self.assertEqual(row['gate'], 'review')
                self.assertEqual(row['gap_ms'], '')
            self.assertEqual(len((folder/'intervals.csv').read_text('utf8').splitlines()), 1)
