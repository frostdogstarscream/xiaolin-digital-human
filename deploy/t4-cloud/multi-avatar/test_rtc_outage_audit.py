from pathlib import Path
import tempfile
import unittest
from rtc_outage_audit import schedule, trace, observed_route, observation_summary


def attempt(case, arm):
    events = []
    tier = 2 if case == "second" else 1
    if tier == 2:
        events.append(dict(tier=1, ms=1, closedMs=200, injected=True, probe=False))
    old = dict(
        tier=tier,
        selected="udp" if tier == 2 else "prflx",
        ms=2300,
        readyMs=2749,
        frameMs=2999,
        armed=arm == "B",
        outageMs=3200,
        connectingMs=5000,
        probe=False,
    )
    events.append(old)
    old["checkedMs"] = 7200 if case == "blink" else 13200
    if case == "blink" or arm == "A":
        old["restoredMs"] = old["checkedMs"]
    else:
        old["closedMs"] = 9200
        events.append(
            dict(
                tier=tier + 1,
                selected="udp" if tier == 1 else "tcp",
                probe=False,
                ms=9200 + tier * 1500 + 400,
                readyMs=14000,
                frameMs=14200,
            )
        )
    events[-1]["questionsMs"] = 21250
    return events


class ObservationTests(unittest.TestCase):
    @staticmethod
    def snapshot(at, **fields):
        item = dict(at=at, count=1, state="succeeded", dtls="connected", same=True,
                    bound=True, candidate="match", nominated=True)
        item.update(fields)
        return item

    def test_frozen_recheck(self):
        p = Path(__file__).resolve().parents[3] / "docs/avatar-engine-rtc-b4108-locked.csv"
        new = schedule(p)
        old = schedule(p.with_name("avatar-engine-rtc-b480-locked.csv"))
        for a, b in zip(new, old, strict=True):
            self.assertEqual({k for k in a if a[k] != b[k]}, {"slot", "runner", "relay_probe"})
            self.assertEqual(a["slot"], "N" + b["slot"][1:])

    def test_recovered_first_read(self):
        for case in ("linger", "blink", "second"):
            events = attempt(case, "B")
            initial = events[int(case == "second")]
            initial["routeReads"] = [self.snapshot(2751, state="in-progress"), self.snapshot(2872)]
            if case != "blink":
                events[-1]["routeReads"] = [self.snapshot(14002)]
            result = observation_summary(events, case)
            self.assertEqual(result["first_reads"], 2)
            self.assertEqual(result["first_wait_ms"], 123)
            self.assertEqual(result["first_initial"], "state_in-progress")

    def test_no_cross_report_combination(self):
        event = attempt("linger", "B")[0]
        first = self.snapshot(2750, state="in-progress")
        for readings in ([], [first], [first, self.snapshot(2870, nominated=False)],
                         [self.snapshot(2750), self.snapshot(2870)],
                         [first, self.snapshot(2870, same=False)],
                         [first, self.snapshot(2870, candidate="wrong")],
                         [first, self.snapshot(2870, id="private")],
                         [first, self.snapshot(2870, count=2)],
                         [first, self.snapshot(2754)], [first, self.snapshot(3201)],
                         [first, self.snapshot(4350)]):
            with self.assertRaises(ValueError):
                observed_route(dict(event, routeReads=readings))


class OutageChecks(unittest.TestCase):
    def test_plan(self):
        p = Path(__file__).resolve().parents[3] / "docs" / "avatar-engine-rtc-b480-locked.csv"
        plan = schedule(p)
        self.assertEqual(len(plan), 42)
        self.assertEqual({row["build"] for row in plan}, {"149303e7af11"})
        self.assertEqual("".join(r["arm"] for r in plan[6:]), "ABBA" * 9)
        with tempfile.TemporaryDirectory() as d:
            altered = Path(d) / "changed.csv"
            altered.write_bytes(p.read_bytes().replace(b"F00", b"F09", 1))
            with self.assertRaises(ValueError):
                schedule(altered)

    def test_scoped_cases(self):
        for case in ("linger", "second", "blink"):
            for arm in "AB":
                with self.subTest(case=case, arm=arm):
                    events = attempt(case, arm)
                    self.assertEqual(trace(events, case, arm)["proof"], "observed")
                    self.assertNotEqual(trace(events, case, "A" if arm == "B" else "B")["proof"], "observed")

    def test_bad_measurements_fail_closed(self):
        for n, key, value in [
            (0, "ms", 250),
            (0, "injected", False),
            (1, "closedMs", 9999),
            (1, "armed", 1),
            (1, "frameMs", 3201),
            (1, "readyMs", None),
            (1, "connectingMs", True),
            (1, "checkedMs", 5300),
            (1, "selected", "tcp"),
            (2, "probe", 1),
            (2, "tier", True),
            (2, "ms", 9400),
            (2, "frameMs", 21500),
            (2, "selected", "udp"),
            (2, "outageMs", 3200),
            (2, "questionsMs", 2120),
        ]:
            events = attempt("second", "B")
            events[n][key] = value
            with self.subTest(key=key, value=value):
                self.assertNotEqual(trace(events, "second", "B")["proof"], "observed")

    def test_incomplete_and_short_cases(self):
        for rows in (None, [], [None], attempt("linger", "B")[:1], attempt("second", "B")):
            self.assertEqual(trace(rows, "linger", "B")["proof"], "peer_count")
        for field, value in (("restoredMs", None), ("closedMs", 7111), ("checkedMs", 13199)):
            old = attempt("blink", "B")[0]
            old[field] = value
            self.assertNotEqual(trace([old], "blink", "B")["proof"], "observed")


if __name__ == "__main__":
    unittest.main()
