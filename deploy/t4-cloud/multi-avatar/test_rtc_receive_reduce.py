import unittest
from rtc_receive_counters import read_samples
from rtc_receive_reduce import reduce_batch
from test_rtc_receive_segments import block


def bracket(at):
    def clocks(start):
        return [[start + i * 2, start + i * 2 + 1, start + i * 2 + 2] for i in range(7)]
    return dict(server=clocks(at), client=clocks(at + 50))


def record(route="prflx", relay=None):
    item = dict(time_ms=82300, window_ms=1000, freezeCount=1, receive_gap_ms=170)
    return dict(route=[12, 12], returncode=0,
                result=dict(route=route, routeSample=dict(relay=relay)),
                stats=dict(media=[item, dict(item, freezeCount=None), dict(item, window_ms=400),
                                  dict(item, time_ms=86000)]))


class ReductionTests(unittest.TestCase):
    def run_batch(self, attempts):
        return reduce_batch([read_samples(block())], bracket(79000), bracket(85000), attempts, index=12)

    def test_identified_routes_and_data_minimization(self):
        counts, rows = self.run_batch([record(), record("relay", "tcp"), record("relay", "udp")])
        self.assertEqual(counts["missing_count"], 3)
        self.assertEqual(counts["outside_bracket"], 3)
        self.assertEqual(counts["short_or_long"], 3)
        self.assertEqual([x["protocol"] for x in rows], ["tcp", "udp"])
        self.assertEqual([x["rx_gap_120"] for x in rows], [1, 2])
        self.assertIsNone(rows[0]["udp_peak"])
        for row in [counts, *rows]:
            self.assertFalse(set(row) & {"time_ms", "slot", "route", "records", "index", "rx_kib"})

    def test_ambiguous_route_or_missing_media_rejects_group(self):
        for bad in (record("relay"), record("host", "tcp"), record("unknown"),
                    dict(record(), route=[12, 5]), dict(record(), returncode=1),
                    dict(record(), stats={})):
            with self.assertRaises(ValueError):
                self.run_batch([record(), bad])
