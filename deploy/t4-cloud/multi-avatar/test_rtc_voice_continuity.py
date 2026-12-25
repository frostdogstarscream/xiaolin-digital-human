from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import rtc_voice_continuity as c


def sample(mode):
    voice, welcomes, stops, follows, questions = c.COUNTS[mode]
    return dict(turns=[dict(firstMs=310)] * voice, remoteAudio=voice, meteredVoice=voice,
                meteredPlays=voice + welcomes, input=[{}] * voice, shapes=[{}] * voice, parts=[{}] * voice,
                shortInputs=[], timingGaps=[], interruptMs=[1630] * stops, monitorHash="new",
                lifecycle=dict(command_followups=follows, voice_stops=follows, direct_questions=questions),
                probe=dict(wakeTrace=[dict(doneMs=430, checkedMs=750, countAtCheck=3)] * welcomes,
                           wakeChecks=welcomes, wakeMs=[1520] * welcomes, residualMs=[0] * stops))


class Continuity(unittest.TestCase):
    def test_counts(self):
        for name in c.COUNTS:
            with self.subTest(name=name):
                self.assertEqual(c.evidence(name, sample(name)), "measured")
        self.assertEqual(c.evidence("long", None), "incomplete")

    def test_metrics_not_interchangeable(self):
        for field, value in [("remoteAudio", 6), ("meteredVoice", 6), ("meteredPlays", 9),
                             ("parts", []), ("timingGaps", [True]), ("turns", []), ("shortInputs", [1])]:
            self.assertEqual(c.evidence("barge", dict(sample("barge"), **{field: value})), "voice")
        r = sample("ordinary")
        r["turns"][0]["firstMs"] = float("nan")
        self.assertEqual(c.evidence("ordinary", r), "voice")

    def test_welcome_each_time(self):
        for field, value in [("wakeChecks", 1), ("wakeTrace", []), ("wakeMs", [None, 1000])]:
            r = sample("idle")
            r["probe"][field] = value
            self.assertEqual(c.evidence("idle", r), "welcome")
        r = sample("idle")
        r["probe"]["wakeTrace"][1] = dict(doneMs=300, checkedMs=500, countAtCheck=1)
        self.assertEqual(c.evidence("idle", r), "welcome")

    def test_command_pairs(self):
        for bad in ([1, 2], [True, 1, 2], [1, 0, 3], [None, 5, 8]):
            self.assertEqual(c.evidence("barge", dict(sample("barge"), interruptMs=bad)), "interrupt")
        r = sample("barge")
        r["probe"]["residualMs"][0] = -1
        self.assertEqual(c.evidence("barge", r), "interrupt")
        r = sample("dialogue")
        r["lifecycle"]["voice_stops"] = 2
        self.assertEqual(c.evidence("dialogue", r), "measured")
        for key in ("direct_questions", "command_followups"):
            r = sample("barge")
            del r["lifecycle"][key]
            self.assertEqual(c.evidence("barge", r), "followup")

    def test_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            z = Path(tmp) / "x.zip"
            for bad in ("bytes", "extra", "name", ""):
                with zipfile.ZipFile(z, "w") as pack:
                    pack.writestr("SHA256SUMS", c.sha(b"js\r\n") + "  a.js\n")
                    pack.writestr("a.js" if bad != "name" else "b.js", b"xx" if bad == "bytes" else b"js\r\n")
                    if bad == "extra":
                        pack.writestr("more", b"")
                if bad:
                    with self.assertRaises(ValueError):
                        c.archive(z)
                else:
                    self.assertEqual(c.archive(z)[1], {"a.js": b"js\n"})
        with self.assertRaises(ValueError):
            c.overlay({"foo": b"x"}, {})
        with self.assertRaises(ValueError):
            c.overlay({}, {c.BASE + "../file": b""})
        with self.assertRaises(ValueError):
            c.watch_hash(b"watch()")

    def inspect(self, n=1, marker="new", *, bad_patch=False, failed=False, misaligned=False):
        plan = [dict(slot=str(i), arm="B", mode="barge", watch="new") for i in range(n)]
        rows = [dict(run=str(i), status="review" if failed else "ok", gaps=0, errors=0,
                     aligned=4, speech=5 if misaligned else 4) for i in range(n)]
        records = [dict(key=f"{i:012x}", poll_arm="B", files={"extra": "unexpected"} if bad_patch else {},
                        result=dict(sample("barge"), monitorHash=marker), stats=dict(monitor_source="x"))
                   for i in range(n)]
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(c, "registered", return_value=(plan, {"B": {}}, {"B": "x"})), \
                patch.object(c, "audit", return_value=dict(runs=rows, checks=[{} for _ in plan])):
            src = Path(tmp)
            (src / "ab.jsonl").write_text("\n".join(map(json.dumps, records)), encoding="utf-8")
            return c.analyze(src, None, None)

    def test_identity_alignment_and_gate(self):
        self.assertEqual(len(self.inspect()["interruptions"]), 3)
        self.assertEqual(self.inspect(marker="old")["runs"][0]["voice_check"], "identity")
        self.assertEqual(self.inspect(misaligned=True)["runs"][0]["voice_check"], "alignment")
        self.assertEqual(self.inspect(failed=True)["interruptions"], [])
        with self.assertRaises(ValueError):
            self.inspect(bad_patch=True)
        with self.assertRaises(ValueError):
            self.inspect(n=5, marker="old")
