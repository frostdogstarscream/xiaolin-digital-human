import unittest

import rtc_wake_delivery as wake


def fixture():
    sample = dict(run="r", sample=1, playMs=200, firstMs=880, secondMs=900,
                  doneMs=740, checkedMs=1280, countAtCheck=17)
    fields = dict(slot="M12", block="B1", mode="calibrated", arm="A", build="test")
    plan = [dict(**fields, phase="primary", position="1")]
    tables = dict(wake=[sample], runs=[dict(**fields, run="r", wake_status="on_time", status="ok")])
    return plan, tables


class BrowserWakeDelivery(unittest.TestCase):
    def test_after_done_can_still_be_on_time(self):
        rows = wake.extract(*fixture())
        self.assertEqual(rows[0]["first_minus_done_ms"], 140)
        group = wake.summarize(rows)[0]
        self.assertEqual(group["after"], 1)
        self.assertEqual(group["not_on_time"], 0)
        self.assertEqual(group["margin_min_ms"], 380)

    def test_check_precedes_sound(self):
        plan, t = fixture()
        t["wake"][0].update(firstMs=1455, secondMs=1465, doneMs=735, checkedMs=1283, countAtCheck=0)
        with self.assertRaises(ValueError):
            wake.extract(plan, t)
        t["runs"][0].update(status="failed", wake_status="late")
        item = wake.summarize(wake.extract(plan, t))[0]
        self.assertEqual(item["admitted"], 0)
        self.assertEqual(item["insufficient"], 1)
        self.assertEqual(item["margin_min_ms"], -182)
        self.assertEqual(item["delta_median_ms"], 720)

    def test_absent_data_not_backfilled(self):
        plan, t = fixture()
        t["wake"].clear()
        t["runs"][0].update(status="failed", wake_status="unmeasured")
        item = wake.summarize(wake.extract(plan, t))[0]
        self.assertEqual((item["missing"], item["unknown_count"]), (1, 1))
        for key in ("delta_median_ms", "delta_p95_ms", "delta_peak_ms", "margin_min_ms"):
            self.assertIsNone(item[key])

    def test_negative_order_ties_and_rounding(self):
        for value, expected in ((50, "before"), (740, "tie"), (880, "after")):
            _, t = fixture()
            sample = t["wake"][0]
            sample.update(firstMs=value, secondMs=1280, countAtCheck=1)
            self.assertEqual(wake.measure(sample)["sequence"], expected)

    def test_reject_contradictions(self):
        for update in (dict(countAtCheck=1), dict(firstMs=True), dict(doneMs=-1),
                       dict(checkedMs=10), dict(firstMs=901), dict(secondMs=1281),
                       dict(countAtCheck=1.5), dict(firstMs=None), dict(secondMs=None)):
            _, t = fixture()
            with self.subTest(update=update), self.assertRaises(ValueError):
                wake.measure(dict(t["wake"][0], **update))

    def test_reject_wrong_or_repeated_identities(self):
        for update in (dict(sample=2), dict(run="other")):
            plan, t = fixture()
            t["wake"][0].update(update)
            with self.assertRaises(ValueError):
                wake.extract(plan, t)
        plan, t = fixture()
        t["wake"] *= 2
        with self.assertRaises(ValueError):
            wake.extract(plan, t)
        plan, t = fixture()
        plan[0]["block"] = "unknown"
        with self.assertRaises(ValueError):
            wake.extract(plan, t)
