import unittest
from copy import deepcopy
from pathlib import Path

from rtc_marker_audit import schedule
from rtc_marker_intervals import parse, submission_boundary
from test_rtc_marker_intervals import channels


class MarkerBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.data = channels(12)
        self.data["readout"] = 12900
        self.wire = dict(read=12900, written=12000, drained=12000, closed=True)
        for r in self.data["markers"]["rows"][10:]:
            r[3:5] = [None, None]
        self.data["markers"]["pending"] = 2

    def test_only_markers_inside_actual_writes_are_usable(self):
        # The penultimate marker is inside a read, beyond the last local write.
        self.wire["read"] = self.data["readout"] = 13200
        preserved = deepcopy(self.data)
        with self.assertRaisesRegex(ValueError, "Unsubmitted"):
            parse(self.data)
        streams = parse(self.data, wire=self.wire)
        self.assertEqual(len(streams[0]), 10)
        self.assertEqual(preserved, self.data)
        self.wire["written"] = 13200
        with self.assertRaisesRegex(ValueError, "Unsubmitted"):
            parse(self.data, wire=self.wire)

    def test_unwritten_bytes_cannot_have_times(self):
        self.wire.update(drained=11999, written=11999)
        with self.assertRaises(ValueError):
            parse(self.data, wire=self.wire)

    def test_final_partial_chunk_bound(self):
        r = dict(readout=32768, inbound=32800)
        w = dict(read=32768, written=17000, drained=16384, closed=True)
        self.assertEqual(submission_boundary(r, w), 17000)
        for change in (dict(read=32769), dict(written=32769), dict(written=16000),
                       dict(drained=16383), dict(drained=0), dict(written=True),
                       dict(closed=1), dict(closed=False), dict(written=None)):
            with self.assertRaises(ValueError):
                submission_boundary(r, dict(w, **change))

    def test_separate_locked_schedules(self):
        docs = Path(__file__).resolve().parents[3] / 'docs'
        for stage, prefix in ((477, 'P'), (488, 'H')):
            items = schedule(docs / f'avatar-engine-rtc-b{stage}-locked.csv')
            self.assertEqual([row["slot"] for row in items], [f'{prefix}{i:02d}' for i in range(26)])
