import unittest

import rtc_crossover_positions as order


def fixture(trial):
    plan, runs, turns = [], [], []
    for i in range(52):
        j = i % 4
        mode = order.MODES[max(0, i // 4 - 1) % 4]
        arm = order.ORDERS[trial][j]
        slot = f"{trial}{i:02d}"
        n = 6 if mode == "ordinary" else 3
        common = dict(slot=slot, block=str(i // 4), mode=mode, arm=arm, build="fake" + arm)
        plan.append(dict(**common, position=str(j + 1), questions=str(n),
                         phase="diagnostic" if i < 4 else "primary"))
        runs.append(dict(**common, run=slot, integration="measured", status="ok",
                         route_ok=1, released=True, model="qwen-audio-3.1-realtime-flash",
                         width=1080, height=1920, target_fps=50, head_tail=n, questions=n,
                         metered=n, wake_status="on_time", aligned=10, speech=10,
                         errors=0, gaps=0, freezes=1, freeze_ms=i, video_lost=0,
                         audio_lost=0, submit_fps=49, callback_fps=47, av_p95=25, detail=171))
        turns.extend(dict(run=slot, turn=k+1, firstMs=1000+k) for k in range(n))
    return plan, dict(runs=runs, turns=turns)


class MirroredPositions(unittest.TestCase):
    def test_position_retained_when_arm_changes(self):
        for trial, expected in (("K", "B"), ("M", "A")):
            rows = order.positions(*fixture(trial), trial)
            self.assertEqual(len(rows), 48)
            self.assertEqual(rows[0]["first_ms"], 1002.5)
            groups = order.summarize(rows)
            self.assertEqual(len(groups), 16)
            self.assertEqual(groups[2]["arm"], expected)
            self.assertEqual(groups[2]["freeze_ms"], sum([6, 22, 38]))

    def test_failure_cannot_be_averaged_away(self):
        plan, tables = fixture("K")
        tables["runs"][6]["integration"] = "refused"
        rows = order.positions(plan, tables, "K")
        self.assertIsNone(rows[2]["freeze_ms"])
        group = order.summarize(rows)[2]
        self.assertEqual(group["measured"], 2)
        self.assertIsNone(group["freeze_ms"])
        self.assertIsNone(group["first_ms_median"])

    def test_reject_identity_and_schedule_changes(self):
        for field, new in (("run", "M04"), ("block", "x"), ("mode", "x"), ("arm", "A"),
                           ("build", "old"), ("slot", "x")):
            plan, tables = fixture("M")
            tables["runs"][7][field] = new
            with self.subTest(field=field), self.assertRaises(ValueError):
                order.positions(plan, tables, "M")
        plan, tables = fixture("M")
        plan[10]["phase"] = "diagnostic"
        with self.assertRaises(ValueError):
            order.positions(plan, tables, "M")

    def test_reject_incomplete_or_ambiguous_turns(self):
        plan, tables = fixture("K")
        saved = tables["turns"].pop()
        with self.assertRaises(ValueError):
            order.positions(plan, tables, "K")
        tables["turns"].extend([saved, dict(run="unknown", turn=6, firstMs=19)])
        with self.assertRaises(ValueError):
            order.positions(plan, tables, "K")

    def test_reject_stale_measured_flag(self):
        for key, value in (("route_ok", 0), ("released", False), ("wake_status", "late"),
                           ("width", 540), ("head_tail", 5), ("errors", 1), ("aligned", 2),
                           ("freezes", True), ("callback_fps", float("nan"))):
            plan, tables = fixture("M")
            tables["runs"][4][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                order.positions(plan, tables, "M")

    def test_cannot_count_the_same_cycle_twice(self):
        rows = order.positions(*fixture("K"), "K")
        with self.assertRaises(ValueError):
            order.summarize(rows + rows[:1])
