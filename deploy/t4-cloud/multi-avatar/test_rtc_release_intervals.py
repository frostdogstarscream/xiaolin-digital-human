import unittest

from rtc_relay_audit import measure_handoff
from rtc_release_intervals import timeline


def sample(arm="B", case="recover"):
    plan = dict(arm=arm, slot="Q00", case=case, phase="diagnostic")
    run = dict(arm=arm, slot="Q00", status="ok", route_ok=1, released=True)
    retire = dict(probe=False, frameMs=500, selected="tcp", lastPresent=990,
                  lastCallback=1000, closedMs=1005)
    if arm == "B":
        retire.update(requestCount=1, confirmed=True, releaseMs=1003, ackMs=1208, wsNextMs=1209)
    else:
        retire["wsNextMs"] = 2505
    desc = retire["wsNextMs"] + 345
    events = [dict(probe=False, injected=True) for _ in range(2)]
    events.extend([retire, dict(probe=True, allocatedMs=920)])
    final = desc
    if case == "rollback":
        events.append(dict(probe=False, ms=desc, injected=True, closedMs=desc+3))
        final += 3300
    route = {"direct": "prflx", "recover": "udp", "rollback": "tcp"}[case]
    new = dict(probe=False, ms=final, readyMs=final+1140, firstPresent=final+1250,
               firstCallback=final+1257, selected=route)
    if case == "direct":
        new["reflexiveMs"] = final+28
    elif case == "recover":
        new["allocatedMs"] = final+114
    events.append(new)
    result = dict(slot=plan["slot"], case=case, final_route=route, issues="",
                  **measure_handoff(events, arm == "B"))
    frames = dict(slot=plan["slot"], evidence="handoff", transition_ok="1", status_ok="1",
                  old_last_ms="990", closed_ms="1005", first_description_ms=str(desc),
                  final_description_ms=str(final), ready_ms=str(final+1140),
                  first_present_ms=str(final+1250), callback_ms=str(final+1257),
                  gap_ms=str(final+1250-990))
    return plan, run, result, events, frames


class ReleaseIntervalsTests(unittest.TestCase):
    def test_each_clock_counted_once(self):
        for arm in ("A", "B"):
            for case in ("recover", "direct", "rollback"):
                r = timeline(*sample(arm, case))
                self.assertEqual(r["interval_status"], "ok")
                self.assertEqual(r["present_gap"], sum(r[k] for k in (
                    "present_to_close", "close_to_ws", "ws_to_description", "retry",
                    "description_to_ready", "ready_to_present")))
                self.assertEqual(r["callback_gap"], r["present_gap"]-3)
                self.assertEqual(r["retry"], 3300 if case == "rollback" else 0)
                if arm == "B":
                    self.assertEqual(r["request_to_receipt"], 205)
                    self.assertEqual(r["close_to_ws"], r["close_to_receipt"] + r["receipt_to_ws"])
                else:
                    self.assertNotIn("request_to_receipt", r)
                    self.assertEqual(r["close_to_ws"], 1500)
                if case == "rollback":
                    self.assertEqual(r["candidate"], "no_udp_expected")
                    self.assertNotIn("description_to_candidate", r)
                else:
                    self.assertEqual(r["description_to_candidate"], 28 if case == "direct" else 114)
                    self.assertEqual(r["description_to_candidate"] + r["candidate_to_ready"], 1140)

    def test_wrong_group_stops_export(self):
        for n, key in [(1, "arm"), (1, "slot"), (2, "case"), (4, "slot")]:
            args = sample()
            args[n][key] = "other"
            with self.assertRaises(ValueError):
                timeline(*args)

    def test_do_not_fill_from_probe_or_late_observation(self):
        for value, expected in [(None, "missing"), (True, "outside"), (9900, "outside")]:
            args = sample()
            args[3][-1]["allocatedMs"] = value
            r = timeline(*args)
            self.assertEqual(r["interval_status"], "ok")
            self.assertEqual(r["candidate"], expected)
            self.assertNotIn("candidate_to_ready", r)

    def test_disagreeing_clocks_are_not_a_zero_gap(self):
        for field in ("first_present_ms", "closed_ms", "callback_ms", "gap_ms"):
            args = sample()
            args[-1][field] = "0"
            r = timeline(*args)
            self.assertEqual(r["interval_status"], "frame_mismatch")
            self.assertNotIn("present_gap", r)

    def test_invalid_trials_keep_slot_but_no_intervals(self):
        for part, key, value in [(1, "status", "busy"), (1, "released", 1),
                                (1, "route_ok", True), (2, "issues", "absent_vote"),
                                (2, "ack_ms", 100), (4, "status_ok", "0")]:
            args = sample()
            args[part][key] = value
            r = timeline(*args)
            self.assertEqual(r["slot"], "Q00")
            self.assertNotIn("present_gap", r)

    def test_malformed_or_duplicate_receipt_and_rollback_order(self):
        for peer, key, val in [(2, "ackMs", True), (2, "requestCount", 2),
                               (2, "releaseMs", 1050), (2, "ackMs", 2000),
                               (4, "closedMs", 9000), (-1, "confirmed", True),
                               (-1, "firstCallback", 6), (-1, "readyMs", False)]:
            args = sample(case="rollback")
            args[3][peer][key] = val
            self.assertNotIn("present_gap", timeline(*args))


if __name__ == "__main__":
    unittest.main()
