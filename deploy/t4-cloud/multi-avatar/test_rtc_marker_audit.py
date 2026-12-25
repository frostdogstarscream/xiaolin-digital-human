import tempfile
from pathlib import Path
import unittest

import rtc_marker_audit as audit
from compare_rtc_trials import verify_switch


class MarkerAudit(unittest.TestCase):
    def setUp(self):
        self.row = dict(
            run="r",
            config="b4slice",
            slice_enabled="True",
            small_enabled="False",
            pause_enabled="False",
            pause_vad="600",
            pause_kiosk="True",
            pause_barge="False",
            margin_enabled="False",
            mode="calibrated",
            reader_verified="1",
            reader_limit="65536",
            reader_readout="80000",
            link_bytes="80000",
            reader_overflow="0",
            reader_invalid="0",
            tcp_reason="consistent",
            frames="200",
        )
        self.extra = dict(
            marker_flag="1",
            marker_status="measured",
            marker_callbacks="200",
            marker_matched="196",
            marker_intervals="199",
            marker_clean="184",
            marker_pending="0",
            marker_coverage="0.98",
        )

    def test_schedule(self):
        path = Path(__file__).resolve().parents[3] / "docs" / "avatar-engine-rtc-b477-locked.csv"
        rows = audit.schedule(path)
        self.assertEqual(len(rows), 26)
        self.assertEqual([p["mode"] for p in rows[:2]], ["calibrated_rate", "calibrated"])
        self.assertEqual(set(p["marker_flag"] for p in rows if p["arm"] == "A"), {"0"})
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "schedule.csv"
            copy.write_bytes(path.read_bytes().replace(b"b4slice", b"changed", 1))
            with self.assertRaises(ValueError):
                audit.schedule(copy)

    def test_runtime_switch(self):
        active = {**self.row, **self.extra}
        inactive = dict(self.row, marker_status="absent", marker_flag="0")
        verify_switch(active, "markers", True)
        verify_switch(inactive, "markers", False)
        for row, arm in ((active, False), (inactive, True), (dict(inactive, marker_pending="0"), False)):
            with self.assertRaises(ValueError):
                verify_switch(row, "markers", arm)
        with self.assertRaises(ValueError):
            verify_switch(active, "pressure", True)

    def test_reject_fabricated_coverage(self):
        for k, v in (
            ("marker_intervals", "200"),
            ("reader_verified", "0"),
            ("reader_limit", "524288"),
            ("link_bytes", "79345"),
            ("marker_matched", "195"),
            ("marker_clean", "68"),
            ("marker_coverage", "NaN"),
            ("marker_pending", "-1"),
            ("frames", "190"),
            ("mode", "ordinary"),
            ("marker_status", "incomplete"),
            ("tcp_reason", "none"),
        ):
            with self.subTest(key=k), self.assertRaises(ValueError):
                verify_switch({**self.row, **self.extra, k: v}, "markers", True)

    def test_invalid_evidence(self):
        p = dict(arm="B", marker_flag="1", marker_meter="digest")
        w = dict(reader_probe="digest", marker_flag=1)
        for bad in (None, True, 0, "1"):
            with self.assertRaises(ValueError):
                audit.summary(dict(w, marker_flag=bad), p)
        values, items = audit.summary(w, p)
        self.assertEqual(values["marker_status"], "incomplete")
        self.assertEqual(items, [])

    def test_precheck(self):
        r = dict(
            status="ok",
            marker_status="measured",
            reader_verified=1,
            reader_limit=65536,
            reader_readout=90000,
            link_bytes=90000,
            tcp_reason="consistent",
            wake_status="on_time",
            released=True,
            route_ok=1,
            relay="tcp",
            ice="relay",
            route_before=12,
            route_after=12,
            questions=3,
            head_tail=3,
            arm="B",
            speech=600,
            aligned=600,
            frames=200,
            marker_callbacks=200,
            marker_clean=180,
            marker_intervals=199,
        )
        self.assertTrue(audit.usable(r))
        for key, value in (
            ("aligned", 599),
            ("marker_callbacks", 199),
            ("route_after", 1),
            ("marker_clean", 101),
            ("marker_status", "low_coverage"),
            ("wake_status", "late"),
        ):
            self.assertFalse(audit.usable(dict(r, **{key: value})))
