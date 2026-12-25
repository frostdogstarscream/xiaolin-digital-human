import unittest

from rtc_receive_counters import clock_bounds, read_samples, observe


def readings():
    lines = ["wlan2,12,4,40"]
    for i in range(101):
        n = i if i < 49 else max(48, i - 5)
        lines.append(f"{80000+i*40},{i*40},{n*4000},{n*6},0,0,{n*5},0")
    return [*lines, "end,25"]


def exchange(t, delta=70):
    return dict(server=[[t + i*10, t + i*10 + 4, t + i*10 + 8] for i in range(7)],
                client=[[t + i*10 + 100, t + i*10 + 104 + delta,
                         t + i*10 + 108] for i in range(7)])


class CounterTests(unittest.TestCase):
    def setUp(self):
        self.samples = read_samples(readings())
        self.window = dict(time_ms=82500, window_ms=1000)

    def result(self, samples=None, udp=True, **window):
        return observe(samples or self.samples, {**self.window, **window}, (-5, 6), index=12, udp=udp)

    def test_clock_delay(self):
        self.assertEqual(clock_bounds(exchange(1), exchange(9000)), (48, 92))
        for a, b in ((exchange(10), exchange(9)), (exchange(1), exchange(9000, 400))):
            with self.assertRaises(ValueError):
                clock_bounds(a, b)
        last = exchange(9000)
        last["client"][0][1] += 300
        with self.assertRaises(ValueError):
            clock_bounds(exchange(1), last)

    def test_flat(self):
        result = self.result()
        self.assertEqual(result["sample"], "observed")
        self.assertEqual((result["receive_flat_ms"], result["udp_flat_ms"]), (200, 200))
        self.assertIsNone(self.result(udp=False)["udp_flat_ms"])

    def test_coverage(self):
        self.assertEqual(self.result(time_ms=80500)["sample"], "outside")
        self.assertEqual(self.result(time_ms=83900)["sample"], "outside")
        lines = readings()
        del lines[50:53]
        self.assertEqual(self.result(read_samples(lines))["sample"], "scheduler")

    def test_low_volume(self):
        lines = readings()
        for n in range(1, 102):
            lines[n] = ",".join(lines[n].split(",")[:2] + ["0"]*6)
        self.assertEqual(self.result(read_samples(lines))["sample"], "low_activity")

    def test_wrong_path(self):
        for off, idx in [((4, 7), 5), ((20, 4), 12), ((0, 233), 12)]:
            with self.assertRaises(ValueError):
                observe(self.samples, self.window, off, index=idx, udp=True)

    def test_truncation_and_resets(self):
        for bad in (readings()[:-1], readings()+["bogus"], readings()[1:]):
            with self.assertRaises(ValueError):
                read_samples(bad)
        for field in (0, 1, 2, 3, 6):
            lines = readings()
            row = lines[51].split(",")
            row[field] = "0" if field else str(int(row[field])+30)
            lines[51] = ",".join(row)
            with self.assertRaises(ValueError):
                read_samples(lines)
