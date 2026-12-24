from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rtc_clip_order import certify, fixture, ORDERS, FIRST, CLIPS, describe


class OrderTest(unittest.TestCase):
    def test_order_and_crossover(self):
        self.assertEqual(ORDERS, ORDERS[::-1])
        self.assertEqual(set(FIRST), {"".join(q) for q in permutations(CLIPS)})
        for i in range(3):
            for char in CLIPS:
                self.assertEqual(sum(s[i] == char for s in ORDERS),4)
        self.assertEqual(ORDERS[0],"ytl")

    def test_only_ordinary_reordered(self):
        path = Path(__file__).with_name("peizong_voice_test.cjs")
        code = fixture(path)
        self.assertEqual(code.count(b"for(const clip of ['wake',...questions])"),1)
        self.assertEqual(code.count(b"for(const clip of questions)"),1)
        self.assertIn(b"assert.equal(mode,'ordinary')",code)
        self.assertIn(b"Unexpected test clip",code)
        self.assertIn(b"for(const clip of ['wake','year','team','listen'])",code)
        with TemporaryDirectory() as folder:
            item = Path(folder)/"example.cjs"
            item.write_bytes(code)
            with self.assertRaises(ValueError):
                fixture(item)

    def test_full_sequence_required(self):
        for code in FIRST:
            slot = dict(order=code)
            rows = [dict(clip=CLIPS[k],chars=10 if k=="y" else 8) for k in code*2]
            self.assertTrue(certify(slot,code,rows))
            for bad in [rows[:-1],rows[::-1],rows[1:]+rows[:1],[],[1]*6,None]:
                self.assertFalse(certify(slot,code,bad))
            with self.assertRaises(ValueError):
                certify(slot,"xxx",rows)
            rows[-1]["chars"] -= 1
            self.assertFalse(certify(slot,code,rows))

    def test_median_is_per_pair(self):
        rows = [dict(same_clip="year", pair=1, sound=x, model=111,create=79,after_create=32,
                     after_notice=-5) for x in (1,4,10,3)]
        r, = describe(rows)
        self.assertEqual((r["n"],r["sound"],r["after_notice"]),(4,3.5,-5))
