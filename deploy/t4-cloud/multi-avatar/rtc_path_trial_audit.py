"""Check the data-only preflight and the real media independently."""
import csv
import hashlib
import json
from pathlib import Path
import re

from rtc_relay_audit import inspect_trace, ordered
from rtc_voice_experiment import audit


PLAN = "da9aa06dfe43e03c583429e65b098fe790d1ab7a8f6ecca79a6d73436570d545"
CASES = ("recover", "direct", "held", "rollback")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def schedule(path):
    from rtc_candidate_order import LOCKED, schedule as early
    if digest(path) == LOCKED[493][3]:
        return early(path, 493)
    if digest(path) != PLAN:
        raise ValueError("Unregistered path trial")
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def inspect(events, case, enabled):
    if case not in CASES or type(enabled) is not bool:
        raise ValueError("Unknown path case")
    held = enabled and case == "held"
    base = ("stay" if held else "rollback") if case == "held" else case
    if (not isinstance(events, list) or not 3 <= len(events) <= 16
            or any(not isinstance(e, dict) or type(e.get("data")) is not bool
                   or type(e.get("probe")) is not bool or type(e.get("tier")) is not int
                   or not 1 <= e["tier"] <= 3 for e in events)
            or not ordered(*(e.get("ms") for e in events))):
        return dict(issues="missing_trace")
    # The direct case has both a STUN discovery and a separate data probe.
    # For a relay the data peer itself supplies the one TURN allocation.
    raw = [e for e in events if not e["data"] or (case not in ("direct", "held") and enabled)]
    row = inspect_trace(raw, base)
    issues = row["issues"].split("|") if row["issues"] else []
    data = [e for e in events if e["data"]]
    root = [e for e in events if not e["probe"]]
    discovery = [e for e in events if e["probe"] and e["tier"] == 1 and not e["data"]]
    row.update(data_count=len(data), accepted=sum(e.get("accepted") is True for e in data),
               checked=sum(e.get("twoWay") is True for e in data), held=sum(e.get("held") is True for e in data),
               path_max_ms=None, presentation_gap_ms=None, retained=0)
    if len(root) < 3:
        return dict(row, issues="missing_media")
    tcp = root[2]
    stop = tcp.get("questionsMs" if held else "closedMs")
    if (not ordered(tcp.get("frameMs"), tcp.get("lastFrameMs"))
            or (held and not ordered(tcp.get("frameMs"), stop, tcp.get("lastFrameMs")))
            or (not held and not ordered(tcp.get("lastFrameMs"), stop, root[-1].get("frameMs")))):
        issues.append("media_timing")
    elif held:
        row["retained"] = 1
    else:
        row["presentation_gap_ms"] = root[-1]["frameMs"] - tcp["lastFrameMs"]
    if any(e.get("proofBound") is not enabled for e in events if e["probe"]):
        issues.append("switch")
    if not enabled:
        if data or any(k in e for e in events for k in ("proofMs", "held", "accepted", "twoWay")):
            issues.append("unexpected_data")
    elif len(data) != 2 or len(discovery) != 2:
        issues.append("proof_count")
    else:
        duration = []
        for i, e in enumerate(data):
            end = stop if i else discovery[1]["ms"]
            if (not e["probe"] or e["tier"] != (1 if case == "direct" else 2)
                    or any(e.get(k) is not True for k in ("waiting", "idleClose", "liveStart", "liveEnd"))
                    or e.get("injected") or any(k in e for k in ("frameMs", "readyMs", "selected"))
                    or not ordered(discovery[i].get("closedMs"), e["ms"], e.get("answerMs"),
                                   e.get("closedMs"), e.get("proofMs"), end)):
                issues.append("proof_lifetime")
                continue
            age = e["closedMs"] - e["ms"]
            duration.append(age)
            if age > 3200:
                issues.append("late_proof")
            if e["tier"] == 2 and not ordered(e["ms"], e.get("allocatedMs"), e["closedMs"]):
                issues.append("allocation")
            if held:
                if (e.get("held") is not True or e.get("reason") != "timeout"
                        or e.get("accepted") is not False or "checkedMs" in e or "twoWay" in e
                        or not 2100 <= age <= 3200):
                    issues.append("held_proof")
            elif (e.get("accepted") is not True or e.get("reason") != "confirmed" or "held" in e
                  or e.get("twoWay") is not True
                  or not ordered(e["answerMs"], e.get("checkedMs"), e["closedMs"])):
                issues.append("receipt")
        row["path_max_ms"] = max(duration, default=None)
    row["issues"] = "|".join(dict.fromkeys(issues))
    return row


def verify(source, path, *, complete=True):
    plans = schedule(path)
    if (source / "plan.csv").read_bytes() != path.read_bytes():
        raise ValueError("Controller schedule mismatch")
    records = [json.loads(l) for l in (source / "ab.jsonl").read_bytes().splitlines()]
    keys = [w.get("key") for w in records]
    if (not 0 < len(records) <= len(plans) or (complete and len(records) != len(plans))
            or any(not isinstance(k, str) or not re.fullmatch("[a-f0-9]{12}", k) for k in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError("Missing or reused trial")
    plans = plans[:len(records)]
    hashes = {k: digest(source / name) for k, name in (
        ("runner","run_flash.py"), ("controller","port94c.py"), ("harness","port.cjs"),
        ("relay_probe","sealed/rtc_relay_upgrade.cjs"))}
    tables = audit(source, plans, "WLAN")
    rows = []
    for p, w, run in zip(plans, records, tables["runs"], strict=True):
        enabled = p["arm"] == "B"
        case = p["case"]
        if (any(p[k] != h for k,h in hashes.items()) or p["path_proof"] != str(int(enabled))
                or type(w.get("path_proof")) is not int or w["path_proof"] != int(enabled)
                or w.get("case") != case or w.get("variant") != "b4upgrade"
                or any(w.get(k) != hashes[k] for k in ("harness", "relay_probe"))):
            raise ValueError("Unregistered setting or capture")
        events = (w.get("result") or {}).get("eventTrace")
        partial = source / (run["run"] + ".partial")
        if not events and partial.is_file() and not partial.is_symlink():
            events = json.loads(partial.read_bytes()).get("events")
        row = inspect(events, case, enabled)
        if run["status"] != "ok" or run.get("route_ok") != 1:
            row["issues"] = (row["issues"] + "|incomplete_session").lstrip("|")
        run.update(recovery_case=case, recovery_issues=row["issues"], recovery_ms=row.get("recovery_ms"),
                   path_enabled=int(enabled), path_checked=row.get("checked"), path_accepted=row.get("accepted"),
                   path_retained=row.get("retained"), path_gap_ms=row.get("presentation_gap_ms"))
        rows.append(dict(slot=p["slot"], case=case, arm=p["arm"], **row))
    if len(records) > 5 and any(row["issues"] for row in rows[:5]):
        raise ValueError("Primary cases before proof diagnostics passed")
    return tables, rows
