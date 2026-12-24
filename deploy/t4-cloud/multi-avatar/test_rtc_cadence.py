import csv
import gzip
import json
from pathlib import Path
import tempfile
import unittest

from rtc_cadence import summarize, export


def obs(n, p, t, r=None, run="a"):
    return dict(run=run, frame=n, presentation_ms=p, display_ms=t, received_ms=r)


def result(*frames):
    return summarize([dict(run='a', frames=len(frames))], frames)[0]


class CadenceTest(unittest.TestCase):
    def test_two_submissions_at_one_callback_are_not_a_freeze(self):
        a = result(obs(1, 20, 33), obs(3, 60, 67), obs(4, 80, 83))
        self.assertEqual((a['multi'], a['multi_through50'], a['skipped']), (1, 1, 1))
        self.assertEqual(a['present_over120'], 0)
        self.assertEqual(a['trace_callbacks'], 33.333)
        self.assertEqual(a['trace_submit'], 50)
        self.assertIsNone(a['freezes'])

    def test_expected_and_receive_are_independent(self):
        a = result(obs(1, 100, 120, 5), obs(2, 221, 250, 145), obs(5, 400, 304, 245),
                   obs(7, 527, 450), obs(9, 647, 449), obs(11, 667, None))
        self.assertEqual((a['present_over120'], a['expected_over120']), (3, 2))
        self.assertEqual((a['receive_ge140'], a['receive_lt140'], a['receive_unknown']), (1, 1, 1))
        self.assertEqual((a['expected_reversed'], a['missing_expected']), (1, 1))
        self.assertEqual((a['multi_unknown'], a['multi_51_120'], a['multi_over120']), (2, 1, 1))
        self.assertEqual(a['skipped'], 5)

    def test_never_count_time_across_reconnect_or_other_run(self):
        rows = [dict(run="a", frames=4), dict(run="b", frames=1)]
        a, b = summarize(rows, [obs(5, 1, 1), obs(6, 21, 21), obs(10, 4, 2, run="b"),
                                obs(1, 8000, 8000), obs(2, 8020, 8020)])
        self.assertEqual((a['span_ms'], a['resets'], a['present_max']), (40, 1, 20))
        self.assertIsNone(b['trace_submit'])
        self.assertIsNone(b['present_p95'])
        self.assertIsNone(result()['expected_max'])

    def test_fail_on_trace_mix_or_bad_clock(self):
        row = dict(run="a", frames=0)
        with self.assertRaises(ValueError):
            summarize([row, row], [])
        with self.assertRaises(ValueError):
            summarize([row], [obs(1, 1, 1)])
        for frames in ([obs(3, 1, 1, run="other")], [obs(1, 88, 88), obs(2, 82, 90)],
                       [obs(True, 1, 1)], [obs(1, 5, 6), dict(obs(3, 8, 8), skipped=0)]):
            with self.assertRaises(ValueError):
                result(*frames)

    def test_export_retains_failure_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root/'avatar-engine-rtc-runs.csv').write_text("run,frames,status,overflow\na,1,late,2\n")
            with gzip.open(root/'frames.jsonl.gz', 'wt') as f:
                print(json.dumps(obs(1, 1, 2)), file=f)
            dest = root/'cadence.csv'
            export(root, dest)
            with dest.open(encoding="utf-8-sig") as f:
                row, = csv.DictReader(f)
            self.assertEqual((row['status'], row['overflow'], row['submit_fps']), ('late', '2', ''))
            with self.assertRaises(FileExistsError):
                export(root, dest)
