import unittest

from rtc_backlog_audit import inspect, recovery


def trial():
    run = dict(slot='local', frozen_ms='0', freezes='0', concealed_ms='0', loss_audio='0')
    secs, audio = [], []
    for i in range(21):
        shared = dict(slot='local', second=str(i))
        # At and just above the buffer limit. The first endpoint is elevated.
        secs.append(dict(shared, at_ms=str(i*1000), audio_tx=str(10+50*i), audio_received=str(i*48000),
                         audio_concealed='0', video_emitted=str(i*50),
                         video_delay_s=str(i*12), freeze_count='0', frozen_ms='0', audio_loss='0'))
        audio.append(dict(shared, elapsed_ms=str(i*1000), interval_ms='1000' if i else '',
                          received='48000' if i else '0', concealed='0', silent='0', other='0',
                          emitted='48000' if i else '0', buffer_ms='240.001' if i else '',
                          packet_delta='4' if i < 2 else '3'))
    return run, secs, audio


class GapRecovery(unittest.TestCase):
    def marks(self, *gaps):
        return recovery(list(gaps), list(range(0, len(gaps)*1000, 1000)))

    def test_no_exposure(self):
        s = self.marks(0, 2, 3, 0)
        self.assertEqual(s['status'], 'ordinary')
        self.assertEqual(s['total_packet_s'], 0)
        self.assertIsNone(s['confirmed'])
        self.assertIsNone(s['to_confirm_ms'])

    def test_low_blips_and_right_censoring(self):
        s = self.marks(0, 6, 3, 9, 0)
        self.assertEqual(s['status'], 'open')
        self.assertIsNone(s['confirmed'])
        self.assertEqual(s['recurrences'], 0)
        self.assertEqual(s['censored'], 1)

    def test_return_then_recurrence(self):
        s = self.marks(0, 8, 3, 2, 7, 0)
        self.assertEqual((s['first_high'], s['confirmed'], s['to_confirm_ms']), (1, 3, 2000))
        self.assertEqual((s['recurrences'], s['status']), (1, 'open'))
        self.assertEqual(self.marks(5, 0, 0, 7, 0, 0)['status'], 'closed')

    def test_integrals_use_sample_spacing(self):
        s = recovery([3,5,5,3,3,7,3], [0,500,1500,2300,3100,4000,5100])
        self.assertEqual(s['early_packet_s'], 5.1)
        self.assertEqual(s['later_packet_s'], 2.2)
        self.assertEqual(s['total_packet_s'], 7.3)

    def test_intervals_and_unavailable_delay(self):
        t, s, a = trial()
        r = inspect(t, s, a)
        self.assertEqual(r['low_windows'], 18)
        self.assertEqual((r['still_high_audio'], r['still_high_video']), (18, 0))
        s[4]['video_emitted'] = s[3]['video_emitted']
        a[5].update(emitted='0', buffer_ms='')
        r = inspect(t, s, a)
        self.assertEqual((r['low_audio'], r['low_video']), (17, 17))
        s[4]['audio_loss'] = '1'
        self.assertEqual(inspect(t, s, a), {'status':'audio_loss'})

    def test_bad_positions_and_counter_resets_are_not_recovery(self):
        for k, v in [('at_ms','1001'), ('second','3'), ('slot','different'),
                     ('video_delay_s','nan'), ('audio_received','5'), ('audio_tx','1'),
                     ('audio_concealed','1'), ('frozen_ms','40')]:
            t, s, a = trial()
            s[7][k] = v
            with self.subTest(counter=k), self.assertRaises(ValueError):
                inspect(t, s, a)
        for gaps, steps in (([0], [0]), ([0, -1], [0,1000]), ([4,2], [0,5010]),
                            ([0,True], [0,800]), ([0,0], [1,1001])):
            with self.assertRaises(ValueError):
                recovery(gaps, steps)
