from pathlib import Path
import unittest

import rtc_card_audit as cards
from test_rtc_speech_audit import trace


PLAN = Path(__file__).resolve().parents[3]/'docs/avatar-engine-rtc-b4145-locked.csv'


def result():
    def report(n):
        return dict(connected=True, endpoint=True, idle=True, visible=True, width=1080, height=1920,
                    route='direct', overflow=0, counters=dict(mic=1, failures=0, text=0, model=0),
                    frames=[[i+1, i*20, i*20-4, 2, i*20+4] for i in range(n)],
                    video=dict(codec='video/h264', frameWidth=1080, frameHeight=1920,
                               framesDecoded=n, framesDropped=n//200, bytesReceived=n*12000, freezeCount=1,
                               freezeMs=723, packetsLost=1),
                    audio=dict(codec='audio/opus', totalSamplesReceived=n*960, bytesReceived=n*70,
                               concealedSamples=0, silentConcealedSamples=0, packetsLost=0))
    return dict(stage='complete', errors=0, refused=0, initial=report(80), report=report(1160),
                windowMs=dict(start=2000, end=23115), end=dict(queue=0, sent=1, samples=295032,
                                                               same=True, enqueueUs=8200),
                decoded=trace(False))


class CardAudit(unittest.TestCase):
    def test_schedule_and_readings(self):
        rows = cards.schedule(PLAN)
        self.assertEqual(len(rows), 30)
        self.assertEqual(''.join(r['arm'] for r in rows[6:]), 'ABBA'*3+'BAAB'*3)
        data, phrases, windows = cards.measure(result(), rows[0], 16_000_000)
        self.assertEqual((len(phrases), len(windows)), (6, 300))
        self.assertEqual((data['matched_heads'], data['matched_tails']), (24, 24))
        self.assertEqual(data['video_freezeMs'], 0)
        self.assertEqual(data['window_fps'], 50)
        self.assertTrue(cards.sufficient(dict(rows[0], gate='measured', **data)))

    def test_missing_fragment_not_replaced(self):
        row = cards.schedule(PLAN)[1]
        raw = result()
        raw['decoded']['speech'][0][0] = None
        data, _, windows = cards.measure(raw, row, 16_000_000)
        self.assertEqual(len(windows), 300)
        self.assertEqual(data['intact_heads'], 5)
        self.assertEqual(data['matched_heads'], 23)
        self.assertFalse(cards.sufficient(dict(row, gate='measured', **data)))
        # A measured defect in a main comparison is retained in full.
        self.assertTrue(cards.sufficient(dict(phase='forward', route='direct', gate='measured', **data)))

    def test_fail_closed(self):
        row = cards.schedule(PLAN)[0]
        for area, name, value in (('initial', 'route', 'tcp'), ('report', 'connected', False),
                                  ('report', 'width', 720), ('end', 'sent', 2), ('end', 'same', False),
                                  ('windowMs', 'end', 14000), ('end', 'queue', 1), ('decoded', 'reads', 20)):
            data = result()
            data[area][name] = value
            with self.subTest(key=name), self.assertRaises(ValueError):
                cards.measure(data, row, 16_000_000)
        with self.assertRaises(ValueError):
            cards.measure(result(), row, 5000)

    def test_counter_restart_or_stale_track(self):
        row = cards.schedule(PLAN)[0]
        for field in ('bytesReceived', 'framesDecoded', 'freezeMs'):
            data = result()
            data['report']['video'][field] = 0
            with self.assertRaises(ValueError):
                cards.measure(data, row, 16_000_000)
        data = result()
        data['report']['frames'][7][1] += 1
        with self.assertRaises(ValueError):
            cards.measure(data, row, 16_000_000)
