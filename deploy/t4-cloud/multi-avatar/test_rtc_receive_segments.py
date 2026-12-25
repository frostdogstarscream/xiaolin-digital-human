import unittest
from rtc_receive_segments import read_segments, observe_one


def block(start=80000, base=1):
    rows = ["wlan2,12,4,40"]
    for i in range(101):
        step = int(i * .22)
        rows.append(f"{start+i*40+step},{i*40},{(base+i)*4000},{(base+i)*6},0,0,{(base+i)*5},0")
    return [*rows, "end,24"]


class SegmentTests(unittest.TestCase):
    def read(self, a, b):
        return read_segments(a+b, count=2, seconds=4)

    def test_bounded_drift_checked_inside_each_original_recording(self):
        pieces = self.read(block(), block(84080, 102))
        for time, sample in [(82500, "observed"), (84500, "outside"), (86600, "observed")]:
            value = observe_one(pieces, dict(time_ms=time, window_ms=1000), (0, 50), index=12, udp=True)
            self.assertEqual(value['sample'], sample)

    def test_bad_chunk_invalidates_batch(self):
        first = block()
        bad = block(84080, 102)
        bad[-2] = bad[-2].replace("88102", "88119")
        for other in [bad, block(84080, 102)[:-1], block(84080, 1), block(82100, 102),
                      block(84100, 102) + block(89000, 210)]:
            with self.assertRaises(ValueError):
                self.read(first, other)

    def test_no_resegmenting_and_no_ambiguous_choice(self):
        with self.assertRaises(ValueError):
            self.read(["wlan2,12,8,40", *block()[1:]], block(84100, 102))
        pieces = self.read(block(), block(84100, 102))
        with self.assertRaises(ValueError):
            observe_one(pieces * 2, dict(time_ms=82500, window_ms=1000), (0, 50), index=12, udp=True)
