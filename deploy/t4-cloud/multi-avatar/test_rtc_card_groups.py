import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import rtc_card_groups as q


def sample():
    return [dict(slot='Y%03d'%(n+6),arm=a,case='fixture',phase='forward',group='forward-direct',
                 route='direct',position=str(n+1),gate='measured',eligible=1,
                 **{k:n+1 for k in q.TOTALS+q.MEDIANS}) for n,a in enumerate('ABBA')]


class FixedCardReports(unittest.TestCase):
    def test_coverage(self):
        block=sample()
        block[1].update(video_freezeMs=600,window_fps=5)
        result=q.compare(block)
        self.assertEqual(result['delta_video_freezeMs'],598)
        self.assertEqual(result['delta_window_fps'],1.5)
        self.assertEqual(result['complete'],1)
        block[2]['first_offset_ms']=None
        result=q.compare(block)
        self.assertNotIn('delta_first_offset_ms',result)
        self.assertNotIn('B_first_offset_ms',result)
        self.assertIn('A_first_offset_ms',result)

    def test_concealment_and_video_freezes_are_separate(self):
        block=sample()
        block[1].update(audio_concealedSamples=0,video_freezeMs=0,video_bytesReceived=630,video_framesDecoded=2)
        block[2].update(audio_concealedSamples=2880,video_freezeMs=0,video_bytesReceived=1370,video_framesDecoded=8)
        result=q.compare(block)
        self.assertEqual(result['B_audio_concealed_ms'],60)
        self.assertEqual(result['B_video_freezeMs'],0)
        self.assertEqual(result['B_video_bytes_per_decoded'],200)
        self.assertEqual(result['B_peak_gap_ms'],3)
        for item in block:
            item['video_framesDecoded']=0
        with self.assertRaisesRegex(ValueError,'frames'):
            q.compare(block)

    def test_missing_or_drifted_stops_comparison(self):
        b=sample()
        b[2]['eligible']=0
        b[1]['gate']='review'
        r=q.compare(b)
        self.assertEqual(r['complete'],0)
        self.assertEqual(r['excluded'],'Y007 Y008')
        self.assertNotIn('delta_window_fps',r)

    def test_order(self):
        for changes in [dict(phase='pilot'),dict(arm='B'),dict(slot='Y007'),
                        dict(position='2'),dict(route='tcp')]:
            rows=sample()
            rows[0].update(changes)
            with self.assertRaises(ValueError):
                q.compare(rows)
        rows=sample()
        for row,a in zip(rows,'BAAB'):
            row.update(phase='reverse',arm=a)
        self.assertEqual(q.compare(rows)['complete'],1)

    def test_boundaries(self):
        windows=[dict(cycle=i//50+1,shift_16k=1600+i//50*16) for i in range(300)]
        self.assertEqual(q.offsets(windows),(100.,5.))
        windows[-3]['shift_16k']=None
        self.assertEqual(q.offsets(windows),(100.,None))
        windows[0]['shift_16k']=None
        self.assertEqual(q.offsets(windows),(None,None))
        for bad in (windows[:-1],windows[::-1]):
            with self.assertRaises(ValueError):
                q.offsets(bad)

    def test_check_origin_and_recompute(self):
        first=sample()[0]
        manifest=dict(driver='d',fixtures={'A':'f'},remote={'A':'r'},edge='e')
        receipts=dict(id=dict(driver='d',mode='offline-card',turn_mode='media-only-v2',remote='r',fixture='f'),
                      nic=dict(edge='e'),browser=dict(initial=dict(serverMatch=True),report=dict(serverMatch=True)),
                      forward=dict(io_failed=0))
        line=dict(first,fragments=300,unmatched=0,false_match=0,tap_drift_ms=2,secret_field='hidden')
        receipts['line']=line.copy()
        windows=[dict(cycle=i//50+1,shift_16k=16) for i in range(300)]
        cycles=[dict(missing_run=0,matched=50)]*6
        with TemporaryDirectory() as temp, patch.object(q,'origin',side_effect=lambda p,k:receipts[k]), \
                patch.object(q.audit,'read',side_effect=lambda p,r:(line.copy(),cycles,windows)):
            path=Path(temp)
            self.assertEqual(q.inspect(path,first,manifest)[0]['gate'],'missing')
            (path/first['slot']).mkdir()
            row,parts,marks=q.inspect(path,first,manifest)
            self.assertEqual(row['gate'],'measured')
            self.assertNotIn('secret_field',row)
            self.assertEqual((len(parts),len(marks)),(6,300))
            for name in ('driver','fixture','remote','turn_mode','mode'):
                with patch.dict(receipts['id'],{name:'foreign'}):
                    self.assertEqual(q.inspect(path,first,manifest)[0]['issue'],'origin')
            receipts['line']['fragments']=2
            self.assertEqual(q.inspect(path,first,manifest)[0]['issue'],'line')

    def test_receive_gaps_do_not_make_new_freeze_claims(self):
        data = dict(windowMs=dict(start=100,end=500),report=dict(frames=[
            [1,90,65,2,108], [2,102,78,3,113], [3,298,275,2,306],
            [5,331,269,1,340], [6,390,None,None,None]]))
        row=dict(callbacks=4,presented=4,duration_ms=288,max_gap_ms=196,stall_count=1,stall_ms=196)
        events=q.intervals('Y000',data,row)
        self.assertEqual([e['receive_step_ms'] for e in events],[197,-6,None])
        self.assertEqual(events[0]['at_ms'],2)
        self.assertEqual(events[0]['long_gap'],1)
        self.assertIsNone(events[2]['receive_to_present_ms'])
        with self.assertRaisesRegex(ValueError,'timeline'):
            q.intervals('Y000',data,dict(row,stall_count=0))

    def test_invalid_pin(self):
        with TemporaryDirectory() as temp:
            p=Path(temp)
            (p/'pinned.json').write_bytes(b'{}')
            with self.assertRaisesRegex(ValueError,'pin'):
                q.verified(p)
