"""The transcript cue, a heard start and network compensation are distinct."""
import csv
from pathlib import Path
import tempfile
import unittest

import rtc_audio_audit as aa


def valid(**changes):
    sample = dict(run="sensitive-id", questions="3", audio_lost="0", concealed="0", status="ok",
                  route_ok="1", peer_stable="1", route_before="12", route_after="12", protocol="udp",
                  ice="prflx", relay="", shape_checks="3", head_tail="3", observed="3", metered="3",
                  probe_gaps="0", released="True", parallel="0", model=aa.MODEL, entry="6445",
                  audio_bytes="45", other="private")
    sample.update(changes)
    return sample


def table(root, name, *rows):
    with (root / f"avatar-engine-rtc-{name}.csv").open("w", newline="", encoding="utf8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


class AudioEvidenceTests(unittest.TestCase):
    def test_counter_cartesian_product(self):
        for packet, samples, tag in [(0, 0, "neither"), (1, 0, "loss_only"),
                                     (0, 120, "concealed_only"), (87, 98563, "both")]:
            record = aa.classify(valid(audio_lost=packet, concealed=samples), [])
            self.assertEqual(record["scope"], "observed")
            self.assertEqual(record["reception"], tag)
            self.assertEqual(record["partial"], 1)
            self.assertIsNone(record["interval_peak"])

    def test_invalid_numeric_values_are_not_zero(self):
        for bad in ("", "+1", "-1", None, False, True, 1.0, float("nan"), "1e2", 2**53, "０"):
            for field in ("audio_lost", "concealed"):
                r = aa.classify(valid(**{field: bad}), [])
                self.assertEqual(r["scope"], "counters")
                self.assertEqual(r["reception"], "unknown")

    def test_scope_exclusion_does_not_discard_counters(self):
        for name, value, scope in (
            ("questions", 0, "speech"), ("observed", "1", "speech"),
            ("metered", "4", "speech"), ("probe_gaps", 1, "speech"),
            ("head_tail", 2, "speech"), ("shape_checks", "1", "speech"),
            ("status", "error", "session"), ("parallel", "1", "session"),
            ("released", "False", "session"), ("audio_bytes", 0, "unverified"),
            ("route_after", 13, "unverified"), ("entry", 6444, "unverified"),
            ("peer_stable", 0, "unverified"), ("route_ok", "", "unverified"),
            ("model", "other", "unverified"), ("protocol", "tcp", "unverified"),
        ):
            r = aa.classify(valid(audio_lost=1, **{name: value}), [])
            self.assertEqual(r["scope"], scope, name)
            self.assertEqual(r["audio_lost"], 1)

    def test_relay_needs_its_own_transport(self):
        self.assertEqual(aa.route(valid()), "direct")
        for relay, mode, profile, path in (
                ("", "relay", "", "unknown"), ("udp", "relay", "", "turn_udp"),
                ("tcp", "relay_tcp", "", "turn_tcp"), ("tcp", "calibrated", "", "other_tcp"),
                ("tcp", "calibrated", "tcp6-stall300-period6", "calibrated")):
            self.assertEqual(aa.route(valid(ice="relay", relay=relay, mode=mode, profile=profile)), path)

    def test_incomplete_intervals_are_never_substituted(self):
        samples = [dict(sample=1, concealed=30, accelerated=2), dict(sample=2, concealed=20, accelerated=1)]
        r = aa.classify(valid(concealed="5"), samples)
        self.assertEqual((r["concealed"], r["interval_concealed"], r["interval_peak"]), (5, 50, 30))
        samples[-1]["concealed"] = ""
        r = aa.classify(valid(concealed="5"), samples)
        self.assertEqual(r["interval_accelerated"], 3)
        self.assertEqual(r["partial"], 1)
        self.assertIsNone(r["interval_concealed"])
        self.assertIsNone(r["interval_peak"])
        with self.assertRaises(ValueError):
            aa.classify(valid(), samples[::-1])

    def test_deduplication_and_privacy(self):
        with tempfile.TemporaryDirectory() as s:
            dest = Path(s) / "public.csv"
            a, b = Path(s) / "rtc-b401", Path(s) / "voice-b401"
            for root in (a, b):
                root.mkdir()
                table(root, "runs", valid())
                table(root, "jitter", dict(sample=1, run="sensitive-id", concealed="0", accelerated="0"))
            self.assertEqual(aa.write([a,b], dest), {"observed": 1})
            data = dest.read_text(encoding="utf8")
            self.assertNotIn("private", data)
            self.assertNotIn("sensitive-id", data)
            self.assertNotIn(aa.MODEL, data)
            with self.assertRaises(FileExistsError):
                aa.write([a], dest)
            table(b, "runs", valid(audio_lost=1))
            with self.assertRaisesRegex(ValueError, "Conflicting"):
                aa.audit([a,b])
            table(b, "jitter", dict(sample=1, run="other"))
            with self.assertRaisesRegex(ValueError, "Unattributed"):
                aa.audit([b])
            with self.assertRaisesRegex(ValueError, "Unexpected"):
                aa.audit([dest])


if __name__ == "__main__":
    unittest.main()
