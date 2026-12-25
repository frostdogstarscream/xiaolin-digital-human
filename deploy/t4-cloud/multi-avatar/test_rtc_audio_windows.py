from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import rtc_audio_windows as meter


def fixture():
    return dict(version=1, reads=9, errors=0, resets=0, stale=0, drops=0,
                starts=1, ends=1, interrupts=0, truncated=0, rows=[
        [1000, 1000, 1, 0, 0, 0, 0, 48000, -3, 0, 0, 0, 0, 1000],
        [1050, 1051, 3, 1, 1, 6, 50000, 50250, 3, 210, 60, 6, 8, 1047],
        [1010, 1011, 2, 1, 0, 30, 100000, 48000, 1, 480, 264, 20, 0, 1000],
        [1000, 990, 4, 1, 0, 0, 0, 48000, 0, 0, 0, 0, 0, 1000],
        [999, 990, 3, 0, 1, 2, 45000, 48000, -1, 30, 0, 5, 0, 1000],
        [999, 997, 0, 0, 0, 0, None, 48000, 0, None, None, 0, 0, None]])


class AudioWindowTests(unittest.TestCase):
    def test_distinct_phases_and_negative_changes(self):
        metadata, rows = meter.describe(fixture())
        self.assertEqual((metadata["scope"], metadata["unknown"]), ("observed", 1))
        groups = {g["state"]: g for g in meter.aggregate(rows)}
        self.assertEqual(groups["reply"]["non_silent"], 216)
        self.assertEqual(groups["reply"]["concealed_ppm"], 10000)
        self.assertEqual(groups["boundary"]["positive_loss"], 3)
        self.assertEqual(groups["boundary"]["negative_loss"], -1)
        self.assertEqual(groups["quiet"]["negative_loss"], -3)
        self.assertIsNone(groups["unknown"]["non_silent"])

    def test_rejects_invented_silence_or_speech(self):
        for i, k, v in [(0, 5, 1), (0, 6, 20000), (2, 5, 0), (2, 6, 3161),
                        (1, 4, 0), (3, 3, 0), (4, 4, 2), (0, 9, None), (2, 10, 490)]:
            record = fixture()
            record["rows"][i][k] = v
            with self.subTest(i=i, k=k), self.assertRaises(ValueError):
                meter.decode(record)

    def test_invalid_types_and_extra_properties_are_blocked(self):
        for record in [dict(fixture(), message="private"), dict(fixture(), version=True),
                       dict(fixture(), truncated=1), dict(fixture(), rows=["private"]),
                       dict(fixture(), reads=4), dict(fixture(), reads=float("inf"))]:
            with self.assertRaises(ValueError):
                meter.decode(record)
        for value in [True, 4.3, "123", None, float("nan"), -1, 2**53]:
            record = fixture()
            record["rows"][0][0] = value
            with self.assertRaises(ValueError):
                meter.decode(record)

    def test_incomplete_meter_cannot_pass(self):
        self.assertEqual(meter.describe(None), (dict(scope="missing"), []))
        self.assertEqual(meter.describe(dict(fixture(), rows=[]))[0]["scope"], "coverage")
        for key in ("stale", "resets", "errors", "drops"):
            self.assertEqual(meter.describe(dict(fixture(), **{key:1}))[0]["scope"], "partial")
        x = fixture()
        x["rows"].pop(2)
        self.assertEqual(meter.describe(x)[0]["scope"], "coverage")

    def test_reproducible_export_preserves_missing_slots(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp)
            summary, detail, slices = meter.export(target, [None, fixture()])
            self.assertEqual((len(summary), len(detail), len(slices)), (2, 6, 10))
            self.assertEqual(detail[0]["index"], 2)
            self.assertIsNone(slices[2]["received"])
            with self.assertRaises(FileExistsError):
                meter.export(target, [None])
            alt = target / "copy"
            alt.mkdir()
            meter.export(alt, [None, fixture()])
            for f in alt.iterdir():
                self.assertEqual(f.read_bytes(), (target / f.name).read_bytes())


if __name__ == "__main__":
    unittest.main()
