import math
from pathlib import Path
import tempfile
import unittest

from rehearsal import STEPS, gates, rehearse
from media_rehearsal import integration


class InertPose:
    def __init__(self):
        self.calls = 0

    async def predict(self, raw):
        self.calls += 1
        return dict(frames=[[0.0]*32 for _ in range(math.ceil(len(raw)*30/32000))],
                    elapsed_ms=0.0)


class TestRehearsal(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    async def test_stages_grants_memory_and_bad_catalogue_rollback(self):
        report = await rehearse(self.tmp)
        self.assertEqual(tuple(s["phase"] for s in report["steps"]), STEPS)
        self.assertEqual([s["version"] for s in report["steps"]], list(range(1, 7)))
        self.assertTrue(all(s["sessions"] == 1 for s in report["steps"]))
        self.assertTrue(report["fault_rollback"] and report["memory_retained"])
        self.assertTrue(report["rollback"] and report["other_visitor_empty"])
        self.assertFalse(report["remaining"] or report["affected_primary"])
        # The rehearsal cannot authorize anything, even if a caller edits its result.
        self.assertEqual({g["status"] for g in report["gates"]}, {"locked", "blocked", "pending"})
        report["gates"][-1]["status"] = "accepted"
        self.assertEqual(gates()[-1]["status"], "locked")

    async def test_no_rerun_over_existing_state(self):
        (self.tmp / "sentinel").touch()
        with self.assertRaises(ValueError):
            await rehearse(self.tmp)
        with self.assertRaises(ValueError):
            await integration(self.tmp, InertPose(), bytes(3200))
        self.assertEqual([x.name for x in self.tmp.iterdir()], ["sentinel"])

    async def test_role_specific_duplex_and_cancel_events(self):
        predictor = InertPose()
        result = await integration(self.tmp, predictor, bytes(6526))
        self.assertEqual(predictor.calls, 2)
        self.assertEqual(result["remaining"], 0)
        self.assertEqual({r["model"] for r in result["roles"]}, {"flash-replay", "seed-replay"})
        for role in result["roles"]:
            self.assertEqual(role["end_blocks"], 1)
            self.assertTrue(role["sample_equal"] and role["second_wake"] and role["dropped_old"])
            self.assertEqual(role["connections_closed"], 2)
            self.assertEqual(role["frames"], 7)


if __name__ == "__main__":
    unittest.main()
