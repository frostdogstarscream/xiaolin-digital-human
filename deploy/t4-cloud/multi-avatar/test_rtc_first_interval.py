"""Check evidence and failure boundaries without media libraries."""
from copy import deepcopy
from unittest import TestCase

from rtc_first_interval import signal


def observation():
    rx = dict(state='succeeded', connected=True, samePair=True, nominated=True, remoteLoop=True,
              dtls='connected', ice='connected', protocol='udp', local='relay', relay='tcp',
              at=420, video=dict(codec='video/H264', frameWidth=1080, frameHeight=1920,
                                 packetsLost=0, bytesReceived=92000, framesDecoded=5, nackCount=0,
                                 packetsReceived=87, pliCount=0),
              audio=dict(codec='audio/opus', packetsLost=0, packetsReceived=4))
    tx = dict(tx_audio_total=8, tx_video_total=99, tx_video_errors=0, tx_audio_errors=0,
              rate_updates=0, rate_errors=0, rate_current=8000000, rate_target=8000000,
              rate_encoded=9, rate_bytes=101000, tx_rtx_total=0)
    y, b = deepcopy(rx), dict(tx)
    y['at'] += 1000
    y['audio']['packetsReceived'] += 39
    y['video']['bytesReceived'] += 700000
    y['video']['packetsReceived'] += 610
    y['video']['framesDecoded'] += 39
    b.update(tx_audio_total=58, tx_video_total=912, rate_encoded=59, rate_bytes=1051000)
    return rx, y, tx, b


class SignalTests(TestCase):
    def test_sustained_queue(self):
        raw = observation()
        initial = deepcopy(raw)
        self.assertEqual(signal(*raw), dict(reason='backlog', span_ms=1000, rx_audio=39, tx_audio=50,
                                           rx_video=610, tx_video=813, receive_bps=5600000, encoded_bps=7600000))
        self.assertEqual(raw, initial)

    def test_one_success_and_same_selected_pair_required(self):
        raw = observation()
        raw[0].update(state='in-progress', connected=False)
        self.assertEqual(signal(*raw)['reason'], 'backlog')
        raw[1].update(state='in-progress', connected=False)
        self.assertEqual(signal(*raw)['reason'], 'unconfirmed')
        raw[0].update(state='succeeded', connected=True)
        self.assertEqual(signal(*raw)['reason'], 'backlog')
        raw[1]['samePair'] = False
        self.assertEqual(signal(*raw)['reason'], 'route')

    def test_invalid_network_never_triggers(self):
        for k, v in (('connected', False), ('nominated', 1), ('samePair', False), ('protocol', 'tcp'),
                     ('local', 'host'), ('relay', 'udp'), ('ice', 'checking'), ('state', 'failed'),
                     ('remoteLoop', False), ('dtls', 'new')):
            for i in (0, 1):
                raw = observation()
                raw[i][k] = v
                self.assertEqual(signal(*raw)['reason'], 'route')

    def test_counter_reset_malformed_and_missing(self):
        for bad in (None, True, -1, '610', 3.0, 1 << 53, 22):
            raw = observation()
            raw[1]['video']['packetsReceived'] = bad
            self.assertEqual(signal(*raw)['reason'], 'invalid')
        for i in range(4):
            raw = list(observation())
            raw[i] = None
            self.assertEqual(signal(*raw)['reason'], 'invalid')

    def test_previous_feedback_or_loss_blocks(self):
        for key in ('rate_updates', 'rate_errors', 'rate_current', 'rate_target',
                    'tx_video_errors', 'tx_audio_errors', 'tx_rtx_total'):
            raw = observation()
            raw[-1][key] = 1
            self.assertNotEqual(signal(*raw)['reason'], 'backlog')
        for kind, key in (('video', 'nackCount'), ('audio', 'packetsLost'),
                          ('video', 'packetsLost'), ('video', 'pliCount')):
            raw = observation()
            raw[1][kind][key] = 1
            self.assertEqual(signal(*raw)['reason'], 'loss')

    def test_both_media_needed(self):
        for key in ('audio', 'video'):
            raw = observation()
            raw[1][key]['packetsReceived'] += 7 if key == 'audio' else 150
            self.assertEqual(signal(*raw)['reason'], 'stable')
            raw[1][key]['codec'] = 'unknown'
            self.assertEqual(signal(*raw)['reason'], 'media')

    def test_cadence_and_rate_boundaries(self):
        for k, value, expected in (('at', 1600, 'window'), ('rate_encoded', 75, 'window'),
                                   ('tx_audio_total', 46, 'cadence'), ('tx_video_total', 2100, 'cadence'),
                                   ('rate_bytes', 810000, 'stable')):
            raw = observation()
            raw[1 if k == 'at' else 3][k] = value
            self.assertEqual(signal(*raw)['reason'], expected)
        raw = observation()
        raw[1]['video']['bytesReceived'] = 1030000
        self.assertEqual(signal(*raw)['reason'], 'stable')
