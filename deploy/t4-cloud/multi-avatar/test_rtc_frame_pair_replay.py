import unittest
from rtc_frame_pair_replay import replay, verify, check_frames


class FramePairTests(unittest.TestCase):
    def test_cross_boundary_and_independent_players(self):
        a, b = replay([[[1, 920, 660, 2], [2, 950, 900, 3], [3, 1130, 910, 2]],
                       [[4, 2200, 1900, 4], [5, 2220, 2010, 1], [6, 2410, 2050, 2]]])
        self.assertEqual((a['paired'], a['shorter_receive'], a['crossed_boundary']), (1, 1, 1))
        self.assertEqual((b['gaps'], b['differing_maxima'], b['crossed_boundary']), (1, 1, 0))

    def test_never_infer_missing_reception(self):
        a, = replay([[[1, 540, 500, 4], [3, 780, 740, 1], [4, 942, None, None]]])
        self.assertEqual((a['gaps'], a['skipped'], a['unavailable'], a['paired']), (2, 1, 1, 0))

    def test_reject_unknown_or_unsafe_trace(self):
        for bad in ([1, 201, 140, 1], [2, 101, 80, 1], [2, 201, None, False],
                    [2, 230, float('nan'), 0], [2, 230, 220, 1, 'secret']):
            with self.assertRaises(ValueError):
                check_frames([[1, 101, 12, 0], bad])

    def test_reject_incomplete_or_mismatched_report(self):
        expected = [[[1, 300, 100, 2], [2, 440, 200, 2]]]
        for results in ([], [{}], [dict(callbacks=2, intervals=1, invalid=0, gaps=0, overflow=0, events=[])]):
            with self.assertRaises(ValueError):
                verify(expected, results)
