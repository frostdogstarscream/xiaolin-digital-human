"""Check only the declared temporary connection-state perturbation and real media evidence."""

import csv
import hashlib
import json
from pathlib import Path
import re

from rtc_voice_experiment import audit

PLAN = "36df27af9f2764a483ab1709849b8b86bd3c52a9dc5b042e0faf6b1eeda5ccfa"
CASES = ("linger", "blink", "second", "blink", "second", "linger", "second", "linger", "blink")
TIER = {1: "prflx", 2: "udp", 3: "tcp"}


def fingerprint(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def schedule(path):
    if fingerprint(path) != PLAN:
        raise ValueError("Outage schedule changed")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        slots = list(csv.DictReader(handle))
    order = [(case, arm) for case in ("linger", "blink", "second") for arm in "AB"]
    order.extend((case, arm) for case in CASES for arm in "ABBA")
    for i, ((case, arm), p) in enumerate(zip(order, slots, strict=True)):
        if (
            p["slot"] != f"F{i:02d}"
            or p["arm"] != arm
            or p["case"] != case
            or p["peer_deadline"] != str(int(arm == "B"))
        ):
            raise ValueError("Unexpected arm or condition")
    return slots


def moment(event, field):
    value = event.get(field)
    if type(value) is not int or not 0 <= value <= 300000:
        raise ValueError("Missing or invalid time")
    return value


def trace(events, case, arm):
    """Retain timing even if a real peer did not recover on schedule."""
    if case not in CASES or arm not in ("A", "B"):
        raise ValueError("Unknown experiment")
    switch = arm == "B"
    second = case == "second"
    replace = switch and case != "blink"
    picked = 2 if second else 1
    state = {"case": case, "deadline": int(switch), "expected_replacement": int(replace)}
    problems = []

    def check(ok, reason):
        if not ok:
            problems.append(reason)

    if (
        not isinstance(events, list)
        or any(not isinstance(e, dict) for e in events)
        or len(events) != picked + int(replace)
    ):
        return dict(state, proof="peer_count")
    try:
        for n, e in enumerate(events, 1):
            check(e.get("tier") == n and type(e["tier"]) is int and e.get("probe") is False, "peer")
            if second and n == 1:
                check(
                    e.get("injected") is True
                    and e.get("selected") is None
                    and moment(e, "ms") <= moment(e, "closedMs") <= moment(events[1], "ms"),
                    "first_attempt",
                )
                continue
            check(e.get("selected") == TIER[n] and not e.get("injected"), "route")
            check(moment(e, "ms") <= moment(e, "readyMs") <= moment(e, "frameMs"), "initial_frame")
        old = events[picked - 1]
        final = events[-1]
        check(old.get("armed") is switch, "activation")
        check(sum("outageMs" in e for e in events) == 1, "outage_count")
        start = moment(old, "outageMs")
        shift = moment(old, "connectingMs") - start
        end = moment(old, "checkedMs") - start
        state.update(connecting_ms=shift, checked_ms=end)
        check(moment(old, "frameMs") <= start and 1790 <= shift <= 2150, "staging")
        planned = 4000 if case == "blink" else 10000
        check(planned - 10 <= end <= planned + 700, "interval")
        if replace:
            closed = moment(old, "closedMs")
            closed_after = closed - start
            retry = moment(final, "ms") - closed
            back = moment(final, "frameMs") - start
            state.update(close_ms=closed_after, next_offer_ms=retry, new_frame_ms=back)
            check(5990 <= closed_after <= 6600 and old.get("restoredMs") is None, "deadline")
            check(1500 * picked - 10 <= retry <= 1500 * picked + 5500, "retry")
            check(back <= 18000, "new_frame")
        else:
            restored = moment(old, "restoredMs") - start
            state["restored_ms"] = restored
            check(end <= restored <= end + 100, "restore")
        ask = moment(final, "questionsMs")
        check(ask >= moment(final, "frameMs") and 17990 <= ask - start <= 20000, "ready")
        check(final.get("closedMs") is None or moment(final, "closedMs") > ask, "unexpected_exit")
    except ValueError:
        problems.append("time")
    return dict(state, proof=",".join(dict.fromkeys(problems)) or "observed")


def analyze(source, plan, *, complete=True):
    slots = schedule(plan)
    if (source / "plan.csv").read_bytes() != plan.read_bytes():
        raise ValueError("Different local schedule")
    signed = {
        "sha256": "B.zip",
        "harness": "port.cjs",
        "runner": "run_flash.py",
        "controller": "port94c.py",
        "relay_probe": "sealed/rtc_peer_outage.cjs",
        "question_file": "sealed/peizong_voice_test.cjs",
        "browser_file": "sealed/rtc_trial_browser.cjs",
    }
    expected = {k: fingerprint(source / name) for k, name in signed.items()}
    if any(p[k] != h for p in slots for k, h in expected.items()):
        raise ValueError("Changed controller or package")
    attempts = [json.loads(l) for l in (source / "ab.jsonl").read_bytes().splitlines()]
    keys = [w.get("key") for w in attempts]
    if (
        not 0 < len(keys) <= len(slots)
        or (complete and len(keys) != len(slots))
        or any(not isinstance(k, str) or not re.fullmatch("[a-f0-9]{12}", k) for k in keys)
        or len(set(keys)) != len(keys)
    ):
        raise ValueError("Invalid session set")
    slots = slots[: len(keys)]
    tables = audit(source, slots, "WLAN")
    data = []
    for p, w, row in zip(slots, attempts, tables["runs"], strict=True):
        active = p["arm"] == "B"
        if (
            any(p[k] != w.get(k) for k in ("harness", "relay_probe", "case", "build", "mode"))
            or type(w.get("peer_deadline")) is not int
            or w["peer_deadline"] != int(active)
        ):
            raise ValueError("Incorrect arm or artifacts")
        reply = w.get("result") or {}
        policy = reply.get("transport") or {}
        steps = trace(reply.get("eventTrace"), p["case"], p["arm"])
        issues = []
        if steps["proof"] != "observed":
            issues.append("trace")
        if (
            policy.get("peer_deadline", False) is not active
            or policy.get("relay_recovery") is not True
            or policy.get("slice_tcp") is not True
            or policy.get("trial") != "b3"
            or any(policy.get(k) for k in ("standby_release", "stats_timeout", "send_time", "repair_burst"))
        ):
            issues.append("switch")
        if (
            row["status"] != "ok"
            or row["site"] != "5e6518d2d099"
            or row["parallel"] != 0
            or row["released"] is not True
            or row["restarts"] != 0
            or row["entry"] != 6445
            or row["build"] != p["build"]
            or row["model"] != p["model"]
            or row["config"] != "b4upgrade"
        ):
            issues.append("session")
        if (
            row["route_ok"] != 1
            or row["route_before"] != 12
            or row["route_after"] != 12
            or (row.get("width"), row.get("height"), row.get("target_fps")) != (1080, 1920, 50)
        ):
            issues.append("media")
        if (
            row["wake_status"] != "on_time"
            or row["wake_checks"] != 1
            or any(row.get(k) != 3 for k in ("questions", "observed", "metered", "shape_checks", "head_tail"))
            or not row.get("speech")
            or row["speech"] != row.get("aligned")
        ):
            issues.append("voice")
        row["outage_check"] = ",".join(issues) or "measured"
        data.append(dict(slot=p["slot"], arm=p["arm"], result=row["outage_check"], **steps))
    if len(keys) > 6 and any(x["result"] != "measured" for x in data[:6]):
        raise ValueError("Invalid probes")
    tables["outages"] = data
    return tables
