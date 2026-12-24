import unittest
from rtc_freeze_windows import label,freeze_rows


class FreezeWindowTests(unittest.TestCase):
    def test_unknown_never_means_no_loss(self):
        self.assertIsNone(label(dict(receive_gap_ms=230,freezeCount=0)))
        w = dict(freezeCount=1,audio_lost=0)
        self.assertEqual(label(w),'loss_unknown')
        self.assertEqual(label(dict(w,video_lost=1)),'with_loss')
        w.update(video_lost=0)
        self.assertEqual(label(w),'receive_unknown')
        self.assertEqual(label(dict(w,receive_gap_ms=140)),'no_loss_receive_gap')
        self.assertEqual(label(dict(w,receive_gap_ms=139)),'no_loss_other')

    def test_prior_and_next_evidence_is_not_merged_or_carried_over_gaps(self):
        base=dict(run='a',audio_lost=0,video_lost=0,receive_gap_ms=260)
        windows=[dict(base,window=1,time_ms=1000,video_lost=2),
                 dict(base,window=2,time_ms=2000,freezeCount=2),
                 dict(base,window=3,time_ms=3000)]
        row,=freeze_rows(windows)
        self.assertEqual(row['category'],'no_loss_receive_gap')
        self.assertEqual(row['prior_loss'],1)
        self.assertEqual(row['next_loss'],0)
        self.assertIsNone(row['freeze_ms'])
        self.assertEqual(row['freezeCount'],2)
        for change in ({'run':'b'}, {'time_ms':4001}, {'window':5}, {'tx_final':1}):
            row,=freeze_rows([*windows[:2],dict(windows[2],**change)])
            self.assertIsNone(row['next_loss'])
