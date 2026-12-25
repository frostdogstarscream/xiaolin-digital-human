import unittest

from rtc_grid_audit import assess


def sample(order):
    arms = 'BA' if order=='BA' else 'AB'
    rows = []
    for i in range(250):
        for arm in arms:
            main = order!='AA' and arm=='B'
            rate = 6800000 if main else 8000000
            rows.append(dict(i=i,arm=arm,rate=rate,bytes=rate//1000,idr=int(i%100==0),us=7000,
                             uv=.1,psnr=40,ssim=.98,center=42,center_ssim=.97))
    return dict(order=order,rows=rows)


class GridReviewTests(unittest.TestCase):
    def test_same_arm_and_reverse_order(self):
        for order in ['AA','AB','BA']:
            info,fail = assess(sample(order),order)
            self.assertFalse(fail)
            self.assertEqual(info[1]['percent'],0 if order=='AA' else -15)
            self.assertEqual(info[0]['frames'],50)

    def test_missing_pair_ids_or_metrics(self):
        for bad in [dict(arm='B'),dict(rate=100),dict(psnr=float('nan')),dict(center=None),
                    dict(ssim=2),dict(bytes=0),dict(idr=False),dict(i=11)]:
            row = sample('AB')
            row['rows'][0].update(bad)
            with self.assertRaises(ValueError):
                assess(row,'AB')

    def test_reference_repeat_and_thresholds(self):
        data = sample('AA')
        data['rows'][0]['bytes']+=1
        self.assertIn('50_repeatability',assess(data,'AA')[1])
        data = sample('BA')
        for row in data['rows'][:100:2]:
            row.update(psnr=38,center_ssim=.95,uv=.15,us=10000,bytes=8801)
        _,fail = assess(data,'BA')
        for reason in ['50_psnr','50_center_ssim','50_chroma','50_volume','50_peak','encode_p95']:
            self.assertIn(reason,fail)
