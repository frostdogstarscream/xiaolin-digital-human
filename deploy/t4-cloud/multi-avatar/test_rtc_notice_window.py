import unittest

from rtc_notice_window import notice


class TestNotice(unittest.TestCase):
    def data(self):
        return dict(events=[{'probe': True, 'outageMs': 10},
                            dict(readyMs=20, frameMs=40, outageMs=100, closedMs=1100)],
                    frames=[[10, 99], [11, 100], [13, 140], [51, 910], [1, 1100]])

    def test_edges_and_skipped_callbacks(self):
        result = notice(self.data())
        self.assertEqual(result, dict(result='closed', ready_to_notice_ms=80,
                                     first_callback_to_notice_ms=60, notice_ms=1000,
                                     callbacks=3, presented_delta=40, presented_fps=40,
                                     peak_with_edges_ms=770, first_lag_ms=0, last_age_ms=190))

    def test_missing_frames_are_not_zero_rate(self):
        r = self.data()
        e = r['events'][1]
        e['restoredMs'] = e.pop('closedMs')
        for frames in [[], [[1, 800]]]:
            row = notice(dict(r, frames=frames))
            self.assertEqual(row['result'], 'restored')
            self.assertNotIn('presented_fps', row)
            self.assertEqual(row['peak_with_edges_ms'], 700 if frames else 1000)

    def test_ambiguous_event_and_order_are_not_assigned(self):
        for extra in [dict(restoredMs=101), dict(frameMs=300), dict(closedMs=100)]:
            r = self.data()
            r['events'][1].update(extra)
            with self.assertRaises(ValueError):
                notice(r)
        for frames in [[[2, 102], [1, 400]], [[1, 501], [2, 500]]]:
            with self.assertRaises(ValueError):
                notice(dict(self.data(), frames=frames))
