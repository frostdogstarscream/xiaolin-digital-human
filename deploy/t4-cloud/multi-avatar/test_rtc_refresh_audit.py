import copy
import unittest
from pathlib import Path

from rtc_refresh_audit import MARKS, sample, schedule, stayed


def read(at=100, **kw):
    info = dict.fromkeys(MARKS, True)
    info.update(at=at, state="succeeded", tx=1, rx=1)
    info.update(kw)
    return info


def probe(*reads, active=True, ok=True):
    e = dict(refresh=active, tier=1, data=True, probe=True, proofBound=True, waiting=True, liveStart=True,
             liveEnd=True, idleClose=True, ms=20, answerMs=68, checkedMs=reads[-1]["at"], accepted=ok,
             proofMs=reads[-1]["at"]+2, closedMs=reads[-1]["at"]+1,
             reads=list(reads), twoWay=ok, reason="confirmed" if ok else "unverified")
    return e


class RefreshTests(unittest.TestCase):
    def test_lock(self):
        p = Path(__file__).resolve().parents[3] / "docs/avatar-engine-rtc-b4107-locked.csv"
        slots = schedule(p)
        self.assertEqual(len(slots), 56)
        self.assertTrue(all(x["path_proof"] == "1" for x in slots))
        self.assertEqual(sum(x["refresh"] == "1" for x in slots), 28)

    def test_full_sample_only(self):
        original = probe(read(), active=False)
        self.assertEqual(sample(original, False, False)[0]["outcome"], "complete")
        two = probe(read(state="in-progress"), read(165))
        self.assertEqual([s["outcome"] for s in sample(two, True, False)], ["in-progress", "complete"])
        for invalid in [dict(two, refresh=False), dict(two, liveEnd=False), dict(two, overflow=True),
                        probe(read(), read(170)), probe(read(rx=0), read(170, tx=0)),
                        probe(read(tx=0), read(170, same=False)),
                        probe(read(nominated=False), read(170)), probe(read(tx=-1), read(170)),
                        probe(read(rx=0), read(101)), probe(read(2600)), probe(read(id="private")),
                        probe(read(state="arbitrary")), probe(read(rx=True))]:
            with self.assertRaises(ValueError):
                sample(invalid, True, False)
        both = dict(two, refresh=False)
        with self.assertRaises(ValueError):
            sample(both, False, False)

    def test_negative(self):
        bad = probe(read(tx=0), read(161, rx=0), read(245, tx=0), read(370, rx=0), ok=False)
        self.assertEqual(len(sample(bad, True, False)), 4)
        missing = probe(read(state="in-progress"), ok=False)
        with self.assertRaises(ValueError):
            sample(missing, True, False)
        missing["refresh"] = False
        self.assertEqual(sample(missing, False, False)[0]["outcome"], "in-progress")

    def test_no_read_after_held(self):
        held = probe(read())
        held.update(held=True, reason="timeout", tier=2, reads=[], accepted=False,
                    closedMs=2520, proofMs=2521, allocatedMs=90)
        for k in ("checkedMs", "twoWay"):
            del held[k]
        self.assertEqual(sample(held, True, True), [])
        for k, value in [("reads", [read()]), ("accepted", True), ("closedMs", 800)]:
            with self.assertRaises(ValueError):
                sample(dict(held, **{k: value}), True, True)

    def test_keep_tcp_requires_two_distinct_windows_and_insufficient_votes(self):
        events = [dict(ms=10*i, tier=i, injected=True, closedMs=10*i+1, probe=False) for i in (1, 2)]
        events.append(dict(tier=3, probe=False, ms=50, readyMs=60, frameMs=100, selected="tcp",
                           questionsMs=85100, lastFrameMs=90000))
        for i in (30100, 60100):
            events.extend([dict(tier=1, ms=i, closedMs=i+10, probe=True, data=False, noStun=True,
                                idleClose=True, waiting=True, proofBound=True),
                           dict(tier=2, ms=i+15, closedMs=i+250, probe=True, data=True, accepted=i==30100)])
        self.assertTrue(stayed(events, "recover"))
        self.assertFalse(stayed(events, "held"))
        self.assertFalse(stayed(events, "direct"))
        for index, change in [(2, dict(closedMs=50000)), (6, dict(accepted=True)), (5, dict(ms=35000))]:
            case = copy.deepcopy(events)
            case[index].update(change)
            self.assertFalse(stayed(case, "recover"))
