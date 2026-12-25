"""Synthetic counter fixtures only. No network or media dependencies."""
import tempfile
import unittest
from pathlib import Path

from rtc_lab_playout import export, review


def fixture():
    rx, tx = [], []
    for i in range(6):
        a = dict(codec='audio/opus',clockRate=48000,sameStream=True,packetsReceived=10+49*i,
                 totalSamplesReceived=2000+48000*i,concealedSamples=480+240*i,
                 silentConcealedSamples=240+60*i,jitterBufferEmittedCount=800+48000*i,
                 jitterBufferDelay=24+1200*i,concealmentEvents=2+i)
        rx.append(dict(at=123+1000*i,samePair=True,audio=a))
        t = dict(rate_first_us=32345,rate_bytes=600+40000*i,rate_target=8000000,
                 rate_current=8000000,tx_audio_total=10+i*50)
        if i>2:
            t.update(rate_feedback_us=2300345)
        tx.append(t)
    return dict(duration=5,samples=rx,sender=tx)


class PlayoutSummaryTests(unittest.TestCase):
    def test_separate_first_silent_and_cumulative(self):
        s,rows = review('L01',fixture())
        self.assertEqual([s[k] for k in ('initial','later','silent','other','first4','tail')],
                         [480,1200,300,900,960,240])
        self.assertEqual(s['concealmentEvents'],5)
        self.assertEqual(s['feedback_after_ms'],2268)
        self.assertEqual(s['peak_gap'],5)
        self.assertIsNone(rows[0]['interval_ms'])
        self.assertEqual(rows[2]['buffer_ms'],25)
        self.assertEqual(s['percent'],0.5)

    def test_optional_fields_absent_or_unavailable(self):
        item = fixture()
        for r in item['samples']:
            for k in ('clockRate','sameStream','concealmentEvents'):
                del r['audio'][k]
        for t in item['sender']:
            t.pop('rate_feedback_us',None)
        item['samples'][1]['audio'].update(jitterBufferEmittedCount=800,jitterBufferDelay=24)
        s,rows = review('L02',item)
        self.assertNotIn('concealmentEvents',s)
        self.assertIsNone(s['feedback_after_ms'])
        self.assertIsNone(rows[1]['buffer_ms'])

    def test_refuse_unknown_and_inconsistent_deltas(self):
        for bad in (dict(clockRate=8000),dict(sameStream=False),dict(totalSamplesReceived=1),
                    dict(silentConcealedSamples=542),dict(silentConcealedSamples=-1),
                    dict(silentConcealedSamples=False),dict(concealedSamples=100000),
                    dict(jitterBufferDelay=float('nan')),dict(insertedSamplesForDeceleration=10)):
            with self.subTest(bad=bad):
                item = fixture()
                item['samples'][2]['audio'].update(bad)
                with self.assertRaises(ValueError):
                    review('L03',item)

    def test_changed_pair_sender_feedback_or_timebase(self):
        for table,bad in [('samples',dict(at=7000)),('samples',dict(samePair=False)),
                          ('sender',dict(rate_feedback_us=90000)),('sender',dict(tx_audio_total=4))]:
            item = fixture()
            item[table][2].update(bad)
            with self.assertRaises(ValueError):
                review('L04',item)

    def test_compare_with_primary_and_preserve_failures(self):
        rows = [dict(slot='L01',state='measured',concealed_later_ms=25),
                dict(slot='L02',state='failed'),dict(slot='L03',state='partial',concealed_later_ms=8)]
        rec = {slot:dict(data=fixture()) for slot in ['L01','L03']}
        with tempfile.TemporaryDirectory() as tmp:
            summary, intervals = export(rows,rec,Path(tmp))
            self.assertEqual(['observed','skipped','invalid'],[s['state'] for s in summary])
            self.assertEqual(len(intervals),6)
            self.assertEqual(summary[-1]['reason'],'primary')


class PlayerTests(unittest.TestCase):
    def setUp(self):
        self.record = dict(trace=dict(frames=[[0]*5+[2,1],[0]*5+[109,4]]),
                           display=dict(total_delta=107,dropped_delta=3,callbacks=90,submissions=105,
                           submitted_without_callback=16,multi_with_refresh_gap=0,rtp_excess=0,
                           rtp_unknown=0,present_over120=1),samples=[dict(video=dict(framesDropped=0))],
                           totalVideoFrames=112,droppedVideoFrames=5)

    def test_independent_counts(self):
        from rtc_lab_playout import presentation
        row = presentation('T01',self.record)
        self.assertEqual([row[k] for k in ('initial','between','after','player_drops',
                                         'inbound_drops','without_callback')],[1,3,1,5,0,16])

    def test_reject_unaligned_player_counter(self):
        from rtc_lab_playout import presentation
        for updates in [dict(totalVideoFrames=109),dict(droppedVideoFrames=3),dict(droppedVideoFrames=99)]:
            with self.assertRaises(ValueError):
                presentation('T01',dict(self.record,**updates))
