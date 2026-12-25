import csv
from pathlib import Path
import tempfile
import unittest

from rtc_allocation_probe import FILES, STEPS
from rtc_allocation_summary import KEYS
from rtc_opus_residency import analyze, bound, export


def snapshots(visible=0, hidden=2, remainder=175):
    samples = []
    for index, seconds in enumerate(STEPS):
        rows = [[FILES.index('opus.py'), 60 + n, 200 + index, 4] for n in range(visible)]
        rows += [[1, k, 100, 3] for k in range(96 - visible)]
        sample = dict.fromkeys(sorted(KEYS), 0)
        sample.update(index=index, elapsed_ms=seconds * 1000, sites=rows, site_count=96 + hidden,
                      other_bytes=remainder, other_blocks=hidden)
        samples.append(sample)
    return samples


class Bounds(unittest.TestCase):
    def test_visible_both_ends(self):
        first, *_, last = bound(snapshots(2))
        self.assertEqual((first['min_delta'], first['max_delta']), (0, 0))
        self.assertEqual((last['line60'], last['line61']), (205, 205))
        self.assertEqual((last['min_delta'], last['max_delta']), (10, 10))

    def test_unranked_is_bounded_by_the_shared_remainder(self):
        result = bound(snapshots())
        self.assertIsNone(result[0]['line60'])
        self.assertEqual((result[-1]['min_delta'], result[-1]['max_delta']), (-175, 175))
        self.assertEqual(bound(snapshots(hidden=3, remainder=295))[-1]['upper_bytes'], 200)

    def test_missing_line_uses_one_cutoff_and_first_sample_uncertainty(self):
        result = bound(snapshots(1))
        self.assertEqual((result[-1]['min_delta'], result[-1]['max_delta']), (-95, 105))
        mixed = snapshots(0)
        mixed[-1] = snapshots(2)[-1]
        self.assertEqual((bound(mixed)[-1]['min_delta'], bound(mixed)[-1]['max_delta']),
                         (235, 410))

    def test_all_visible_no_unaccounted_sites(self):
        data = snapshots(1, 0, 0)
        for row in data:
            row['sites'] = row['sites'][:1]
            row['site_count'] = 1
        last = bound(data)[-1]
        self.assertEqual((last['lower_bytes'], last['upper_bytes']), (205, 205))

    def test_rank_and_remainder_are_mandatory(self):
        data = snapshots(2)
        data[2]['sites'].reverse()
        for bad in (data, snapshots()[:-1], snapshots(hidden=1, remainder=101),
                    snapshots(hidden=0, remainder=1)):
            with self.assertRaises(ValueError):
                bound(bad)

    def test_csv_join_and_exclusive_write(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            def write(name, rows):
                with (root / f'avatar-engine-rtc-{name}.csv').open('w', newline='', encoding='utf8') as f:
                    writer = csv.DictWriter(f, fieldnames=list(rows[0]))
                    writer.writeheader()
                    writer.writerows(rows)
            run = 'abcde1234567-memory'
            write('runs', [dict(run=run, slot='F01', mode='memory', memory_samples=6)])
            samples, sites = [], []
            for s in snapshots(2):
                for k, line, size, n in s.pop('sites'):
                    sites.append(dict(run=run, index=s['index'], module=FILES[k],
                                      line=line, size=size, blocks=n))
                samples.append(dict(run=run, **s))
            write('allocation-samples', samples)
            write('allocation-sites', sites)
            dst = root / 'derived.csv'
            data = export(root, dst)
            self.assertEqual(data[-1]['max_delta'], 10)
            self.assertNotIn(run, dst.read_text(encoding='utf8'))
            with self.assertRaises(FileExistsError):
                export(root, dst)
            for key, invalid in [('run', 'ffffffffffaa-memory'), ('size', '-1'),
                                 ('index', '6'), ('module', 'unknown')]:
                sites[0][key], original = invalid, sites[0][key]
                write('allocation-sites', sites)
                with self.assertRaises(ValueError):
                    analyze(root)
                sites[0][key] = original
