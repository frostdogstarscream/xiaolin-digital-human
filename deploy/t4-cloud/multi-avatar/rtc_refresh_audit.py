"""Bounded post-echo sampling, separate from route and voice success."""
import csv
import json
import re

from rtc_path_trial_audit import digest, inspect
from rtc_relay_audit import ordered
from rtc_voice_experiment import audit

LOCK = "623f5874ba292fc7cde49dcc9f023c025c22e2d4df72bf2e637722b01737f16e"
CHANGES = (60, 80, 120)
MARKS = ("transport", "dtls", "nominated", "udp", "peer", "kind", "same", "connected")
STATES = ("succeeded", "in-progress", "failed", "frozen", "waiting", "other")


def schedule(path):
    if digest(path) != LOCK:
        raise ValueError("Unregistered capture order")
    with path.open(encoding="utf-8-sig", newline="") as source:
        plan = list(csv.DictReader(source))
    if len(plan) != 56:
        raise ValueError("Unexpected count")
    for i, row in enumerate(plan):
        if (row["slot"] != f"G{i:02d}" or row["arm"] not in ("A", "B")
                or row["path_proof"] != "1" or row["refresh"] != str(int(row["arm"] == "B"))
                or (row["phase"] == "diagnostic") != (i < 8)):
            raise ValueError("Bad assignment")
    return plan


def read_status(read):
    if (not isinstance(read, dict) or set(read) != {*MARKS, "state", "tx", "rx", "at"}
            or not ordered(read.get("at")) or read.get("state") not in STATES
            or any(type(read[k]) is not bool for k in MARKS)
            or any(type(read[k]) is not int or read[k] not in (-1, 0, 1) for k in ("tx", "rx"))):
        raise ValueError("Unrecognized data in a sample")
    failed = [k for k in MARKS if not read[k]]
    if read["state"] != "succeeded":
        failed.append(read["state"])
    for k in ("tx", "rx"):
        if read[k] != 1:
            failed.append(k + ("_missing" if read[k] < 0 else "_zero"))
    retry = (all(read[k] for k in MARKS) and read["state"] in STATES[:2]
             and min(read["tx"], read["rx"]) >= 0 and bool(failed))
    return "|".join(failed) or "complete", retry


def sample(e, active, held):
    """Never infer multiple positive reads from the last observer flag."""
    if (e.get("refresh") is not active or e.get("overflow") or e.get("tier") not in (1, 2)
            or any(e.get(k) is not True for k in
                   ("data", "probe", "proofBound", "waiting", "liveStart", "liveEnd", "idleClose"))
            or not ordered(e.get("ms"), e.get("answerMs"), e.get("closedMs"), e.get("proofMs"))
            or e["closedMs"] - e["ms"] > 3200
            or (e["tier"] == 2 and not ordered(e["ms"], e.get("allocatedMs"), e["closedMs"]))):
        raise ValueError("Unbound or late probe")
    reads = e.get("reads")
    if held:
        if (e.get("held") is not True or e.get("accepted") is not False or e.get("reason") != "timeout"
                or reads != [] or "checkedMs" in e or "twoWay" in e or e["closedMs"] - e["ms"] < 2100):
            raise ValueError("Expected timeout without stats")
        return []
    if (not isinstance(reads, list) or not 1 <= len(reads) <= (4 if active else 1)
            or "held" in e or not ordered(e["answerMs"], e.get("checkedMs"), e["closedMs"])):
        raise ValueError("Missing post-echo evidence")
    rows = []
    eligible = False
    for i, read in enumerate(reads):
        status, again = read_status(read)
        if (not ordered(e["answerMs"], read["at"], e["closedMs"])
                or i and (not eligible or read["at"] - reads[i-1]["at"] < CHANGES[i-1] - 5)):
            raise ValueError("Unexpected sample order")
        rows.append(dict(number=i+1, age_ms=read["at"] - e["ms"], since_first_ms=read["at"] - reads[0]["at"],
                         outcome=status))
        eligible = again
    last = reads[-1]
    positive = rows[-1]["outcome"] == "complete"
    twoway = (all(last[k] for k in ("transport", "dtls", "nominated", "udp", "kind"))
              and last["tx"] == last["rx"] == 1 and last["state"] == "succeeded")
    if (not 0 <= last["at"] - e["checkedMs"] <= 25 or e.get("twoWay") is not twoway
            or e.get("accepted") is not positive or e["reason"] != ("confirmed" if positive else "unverified")
            or positive and rows[-1]["age_ms"] > 2500
            or active and eligible and len(reads) < 4 and rows[-1]["age_ms"] < 2200):
        raise ValueError("Inconsistent probe outcome")
    return rows


def stayed(events, case):
    """Distinguish a safely retained TCP connection from a successful switch."""
    media = [e for e in events if not e["probe"]]
    if (case == "held" or len(media) != 3 or [e["tier"] for e in media] != [1, 2, 3]
            or not all(e.get("injected") is True and ordered(e["ms"], e.get("closedMs")) for e in media[:2])):
        return False
    tcp = media[-1]
    if (tcp.get("selected") != "tcp" or "closedMs" in tcp
            or not ordered(tcp["ms"], tcp.get("readyMs"), tcp.get("frameMs"), tcp.get("questionsMs"),
                           tcp.get("lastFrameMs")) or tcp["questionsMs"] - tcp["frameMs"] < 84900):
        return False
    windows = []
    for e in events[3:]:
        if not e["probe"] or not ordered(tcp["frameMs"], e.get("ms"), e.get("closedMs"), tcp["questionsMs"]):
            return False
        if not e["data"]:
            if (e["tier"] != 1 or e.get("proofBound") is not True or e.get("waiting") is not True
                    or e.get("idleClose") is not True):
                return False
            windows.append([e])
        elif not windows or e["ms"] < windows[-1][-1]["closedMs"]:
            return False
        else:
            windows[-1].append(e)
    if len(windows) != 2 or not 27000 <= windows[1][0]["ms"] - windows[0][0]["ms"] <= 35000:
        return False
    votes = []
    for window in windows:
        checks = window[1:]
        if case == "direct":
            if not checks or checks[0]["tier"] != 1 or "reflexiveMs" not in window[0]:
                return False
            if [d["tier"] for d in checks] != ([1] if checks[0]["accepted"] else [1, 2]):
                return False
        elif [d["tier"] for d in checks] != [2] or not window[0].get("noStun"):
            return False
        votes.extend(d["tier"] for d in checks if d["accepted"])
    return len(votes) < 2 or votes[0] != votes[1]

def observe(events, plan, run, check):
    case, active = plan["case"], plan["arm"] == "B"
    info = inspect(events, case, True)
    reads = []
    route = info.get("issues") or ""
    gate = []
    if (run["site"] != "5e6518d2d099" or run["parallel"] != 0 or run["released"] is not True
            or run["restarts"] != 0 or run["entry"] != 6445 or run["build"] != plan["build"]
            or run["model"] != plan["model"] or run["config"] != "b4upgrade"
            or (run["route_before"], run["route_after"]) != (12, 12)
            or (run.get("width"), run.get("height"), run.get("target_fps")) != (1080, 1920, 50)):
        gate.append("session")
    if (run["wake_status"] != "on_time" or run["wake_checks"] != 1
            or any(run.get(k) != 3 for k in ("questions", "observed", "metered", "shape_checks", "head_tail"))
            or not run.get("speech") or run["speech"] != run.get("aligned")):
        gate.append("voice")
    outcome = "incomplete"
    try:
        if route in ("missing_trace", "missing_media"):
            raise ValueError("Trace")
        data = [e for e in events if e["data"]]
        for n, e in enumerate(data, 1):
            captured = sample(e, active, case == "held")
            reads.extend(dict(slot=plan["slot"], probe=n, tier=e["tier"], **v) for v in captured)
        if not route and run["route_ok"] == 1 and run["status"] == "ok":
            outcome = "as_planned"
        elif (stayed(events, case) and (run["ice"], run["relay"]) == ("relay", "tcp")
              and (run["status"] == "ok" or (run["status"] == "environment_review"
                   and check["reason"] == "route_review"))):
            outcome = "retained_unverified"
        else:
            gate.append("route")
    except (KeyError, TypeError, ValueError):
        gate.append("evidence")
    first = [r for r in reads if r["number"] == 1]
    recovered = sum(r["number"] > 1 and r["outcome"] == "complete" for r in reads)
    summary = dict(slot=plan["slot"], case=case, arm=plan["arm"], outcome=outcome,
                   checks=len(first), initial_missing=sum(r["outcome"] != "complete" for r in first),
                   refreshed=len(reads)-len(first), recovered=recovered,
                   accepted=info.get("accepted"), held=info.get("held"), gap_ms=info.get("presentation_gap_ms"),
                   max_age_ms=info.get("path_max_ms"), gate="|".join(gate) or "measured", route_issues=route)
    return summary, reads


def verify(source, plan, *, complete=True):
    slots = schedule(plan)
    if (source / "plan.csv").read_bytes() != plan.read_bytes():
        raise ValueError("Unexpected controller schedule")
    hashes = {k: digest(source / name) for k, name in (
        ("runner", "run_flash.py"), ("controller", "port94c.py"), ("harness", "port.cjs"),
        ("relay_probe", "sealed/rtc_relay_upgrade.cjs"), ("refresh_probe", "sealed/rtc_probe_refresh.cjs"),
        ("sha256", "B.zip"), ("question_file", "sealed/peizong_voice_test.cjs"),
        ("browser_file", "sealed/rtc_trial_browser.cjs"))}
    records = [json.loads(line) for line in (source / "ab.jsonl").read_bytes().splitlines()]
    keys = [item.get("key") for item in records]
    if (not 0 < len(records) <= len(slots) or complete and len(records) != len(slots)
            or any(not isinstance(k, str) or not re.fullmatch("[a-f0-9]{12}", k) for k in keys)
            or len(set(keys)) != len(keys) or any(p[k] != h for p in slots for k,h in hashes.items())):
        raise ValueError("Invalid session set or artifact changed")
    slots = slots[:len(records)]
    t = audit(source, slots, "WLAN")
    rows, samples = [], []
    for p, w, run, check in zip(slots, records, t["runs"], t["checks"], strict=True):
        if (any(p[k] != w.get(k) for k in ("harness", "relay_probe", "refresh_probe", "case", "build", "mode"))
                or any(type(w.get(k)) is not int or w[k] != int(p[k]) for k in ("path_proof", "refresh"))
                or w.get("variant") != "b4upgrade"):
            raise ValueError("Unexpected probe or arm")
        result = w.get("result") or {}
        policy = result.get("transport") or {}
        row, details = observe(result.get("eventTrace"), p, run, check)
        if (policy.get("trial") != "b3" or policy.get("relay_recovery") is not True
                or policy.get("slice_tcp") is not True or any(policy.get(k) for k in (
                    "standby_release", "stats_timeout", "verified_release", "peer_deadline", "repair_burst"))):
            row["gate"] = "switch"
        run.update(recovery_case=p["case"], recovery_issues=row["route_issues"],
                   path_enabled=1, path_checked=row["checks"], path_accepted=row["accepted"],
                   path_retained=int(row["outcome"] == "retained_unverified" or
                                     p["case"] == "held" and row["outcome"] == "as_planned"),
                   path_gap_ms=row["gap_ms"])
        rows.append(row)
        samples.extend(details)
    if len(slots) > 8 and any(row["gate"] != "measured" for row in rows[:8]):
        raise ValueError("Missing diagnostic evidence")
    return t, rows, samples


def write(root, rows, samples):
    for name, values in (("proofs", rows), ("reads", samples)):
        if not values:
            continue
        with (root / (name + ".csv")).open("x", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=values[0], lineterminator="\n")
            writer.writeheader()
            writer.writerows(values)
