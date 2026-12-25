import unittest
from rtc_receive_summary import summary


def window(index, receive, udp, frozen=1, **kw):
    return dict(slot="test-secret", index=index, sample="observed", freezes=frozen,
                udp=int(udp is not None), receive_flat_ms=receive, udp_flat_ms=udp,
                time_ms=99999123456, **kw)


class SummaryTests(unittest.TestCase):
    def test_partition_inclusive_threshold_and_privacy(self):
        data = [window(i, nic, udp, tx_gap=i, rx_gap=None) for i, (nic, udp) in enumerate(
            ((119, 119), (120, 20), (0, 120), (125, 130)))]
        row, = summary(data)
        self.assertEqual(row["observed"], 4)
        self.assertEqual([row[k] for k in ("both", "udp_only", "nic_only", "neither")], [1] * 4)
        self.assertEqual((row["tx_gap_available"], row["rx_gap_available"]), (4, 0))
        self.assertNotIn("99999123456", str(row))
        self.assertNotIn("test-secret", str(row))

    def test_no_udp_in_tcp_and_no_silent_drops(self):
        first, last = summary([window(1, 121, None), window(2, 121, 135, 0),
                               dict(slot="x", index=3, udp=1, freezes=0, sample="outside")])
        self.assertEqual((first["protocol"], first["nic_only"], first["both"]), ("tcp", 1, None))
        self.assertIsNone(first["udp_peak"])
        self.assertEqual((last["frozen"], last["observed"], last["outside"]), (0, 1, 1))

    def test_unobserved_not_zero(self):
        row, = summary([dict(slot="x", index=2, udp=1, freezes=2, sample="scheduler")])
        self.assertEqual(row["scheduler"], 1)
        self.assertEqual(row["observed"], 0)
        self.assertIsNone(row["neither"])

    def test_reject_duplicate_mismatch_and_unrecognized(self):
        item = window(1, 1, 1)
        for invalid in ([item, item], [dict(item, udp=0)], [dict(item, udp_flat_ms=None)],
                        [dict(item, sample="unknown")], [dict(item, freezes=-1)]):
            with self.assertRaises(ValueError):
                summary(invalid)
