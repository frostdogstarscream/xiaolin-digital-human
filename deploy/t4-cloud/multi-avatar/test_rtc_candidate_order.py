"""Protect timing gates and the sealed network program."""
import tempfile
from pathlib import Path
import unittest

from rtc_candidate_order import LOCKED, relocate, schedule


DOC = Path(__file__).resolve().parents[3] / "docs"


class CandidateOrderTests(unittest.TestCase):
    def test_order_is_identical_to_the_registered_predecessor(self):
        for n, count in ((489, 20), (490, 14), (491, 14), (492, 32), (493, 53)):
            rows = schedule(DOC / f"avatar-engine-rtc-b{n}-locked.csv", n)
            self.assertEqual(len(rows), count)
            self.assertEqual(len({(x['runner'], x['relay_probe']) for x in rows}), 1)

    def test_edited_schedule_is_rejected(self):
        stage = 489
        old = LOCKED[stage][0]
        with tempfile.TemporaryDirectory() as tmp:
            for i in (old, stage):
                p = DOC / f"avatar-engine-rtc-b{i}-locked.csv"
                (Path(tmp) / p.name).write_bytes(p.read_bytes())
            target = Path(tmp) / p.name
            self.assertEqual(len(schedule(target, stage)), 20)
            target.write_bytes(target.read_bytes().replace(b"V00", b"V10"))
            with self.assertRaises(ValueError):
                schedule(target, stage)

    def test_do_not_relocate_twice_or_patch_an_unrelated_peer(self):
        for bad in ("", Path(__file__).with_name("rtc_relay_upgrade.cjs").read_text("utf8")):
            with self.assertRaises(ValueError):
                relocate(bad)
