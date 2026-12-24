import json
from pathlib import Path
import tempfile
import unittest

from rtc_encode_summary import samples, summarize, lag, export


def fixture():
    rows = []
    for i in range(156):
        for arm in 'AB':
            low = arm=='B' and i<50
            rate = 5_000_000 if low else 8_000_000
            row = dict(i=i, arm=arm, bytes=150 if low else 200, idr=int(i==0),
                       target=rate, reported=rate, unsafe='redact this')
            for area in ('image','face','mouth'):
                row.update({area+'_equal':0,area+'_psnr':38 if low else 40,
                            area+'_ssim8':.97 if low else .99})
            if i:
                row.update(source_motion=(i**2)%17,decoded_motion=(i**2)%17)
            rows.append(row)
    return dict(frames=156,pairs=rows)


class EncodeSummary(unittest.TestCase):
    def test_paired_deltas_and_release(self):
        result = summarize(samples(fixture()))
        self.assertEqual(result['start']['n'],50)
        self.assertEqual(result['start']['changed_sizes'],50)
        self.assertEqual(result['rest']['n'],106)
        self.assertEqual(result['rest']['byte_delta_percent'],0)
        self.assertEqual(result['start']['byte_delta_percent'],-25)
        self.assertEqual(result['start']['image_psnr']['delta']['median'],-2)
        self.assertAlmostEqual(result['start']['mouth_ssim8']['delta']['median'],-.02)
        self.assertEqual(result['all']['A']['lag_frames'],0)
        self.assertEqual(result['all']['B']['lag_frames'],0)

    def test_no_silent_acceptance(self):
        for index, change in [(0,{'i':1}), (1,{'arm':'A'}), (5,{'source_motion':.2}),
                              (101,{'target':5_000_000}), (102,{'bytes':True}),
                              (7,{'image_psnr':float('nan')}),(8,{'image_ssim8':float('inf')}),
                              (0,{'mouth_equal':1}), (80,{'face_equal':False})]:
            data = fixture()
            data['pairs'][index].update(change)
            with self.assertRaises(ValueError):
                samples(data)
        data = fixture()
        with self.assertRaises(ValueError):
            samples(dict(data,error='invalid'))
        del data['pairs'][-1]
        with self.assertRaises(ValueError):
            samples(data)

    def test_never_replace_infinite_psnr_with_zero(self):
        data = fixture()
        data['pairs'][0].update(face_equal=1, face_ssim8=1., face_psnr=None)
        values = summarize(samples(data))['start']['face_psnr']
        self.assertEqual(values['A']['n'],49)
        self.assertEqual(values['B']['n'],50)
        self.assertEqual(values['delta']['n'],49)

    def test_motion_requires_unique_optimum(self):
        rows = [dict(source_motion=i%2,decoded_motion=i%2) for i in range(32)]
        self.assertIsNone(lag(rows))
        rows = [dict(source_motion=i**2%17,decoded_motion=(i-2)**2%17) for i in range(64)]
        self.assertEqual(lag(rows),2)

    def test_export_only_checked_fields_and_never_replace_evidence(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            f = root/'private.json'
            f.write_text(json.dumps(fixture()),encoding='utf8')
            export(f,root/'out')
            for item in (root/'out').iterdir():
                self.assertNotIn('redact',item.read_text(encoding='utf8'))
            with self.assertRaises(FileExistsError):
                export(f,root/'out')
