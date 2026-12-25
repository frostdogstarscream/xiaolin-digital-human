"""Verify one opt-in combination. No raw signaling or application content is exported."""
import csv
import json
import re

from rtc_path_trial_audit import digest, inspect
from rtc_relay_audit import measure_handoff
from rtc_release_intervals import timeline
from rtc_voice_experiment import audit


PLAN = "190f40fda64bef07f73d3a91f4d2bb5def0bc79559901d01045404336f5f7485"
CLAIM = ("requestCount", "ackMs", "releaseMs", "confirmed", "wsNextMs")


def schedule(path):
    if path.is_symlink() or digest(path) != PLAN:
        raise ValueError("Unexpected verified retirement plan")
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def inspect_retirement(events, case, enabled):
    if type(enabled) is not bool:
        raise ValueError("Expected explicit arm")
    # Both arms require the data peer. Track its frame callback separately
    # from presentationTime. These use distinct browser observations.
    result = inspect(events, case, True)
    result["path_callback_gap_ms"] = result.pop("presentation_gap_ms", None)
    if case == "held":
        if (not result.get("retained") or any(k in e for e in events for k in CLAIM)):
            result["issues"] = (result["issues"]+"|unexpected_retirement").lstrip("|")
        return result
    proof = measure_handoff(events, enabled)
    result.update(proof)
    if proof["handoff_issue"]:
        result["issues"] = (result["issues"]+"|"+proof["handoff_issue"]).lstrip("|")
    if enabled and not result["issues"]:
        receipts = [e["proofMs"] for e in events if e["data"]]
        if not receipts or receipts[-1] > events[2]["releaseMs"]:
            result["issues"] = "premature_release"
    return result


def check_clock(rows, events, case):
    """WebSocket constructor to first description, then last description to connected."""
    if case == "held":
        return dict(signaling="retained")
    if (not isinstance(rows, list) or len(rows) > 20 or any(
            type(x) is not dict or x.keys() != {"stage", "start", "first", "end"}
            or x["stage"] not in ("config", "offer")
            or any(type(x[k]) is not int for k in ("start", "first", "end"))
            or not 0 <= x["start"] <= x["first"] <= x["end"] for x in rows)):
        return dict(signaling="no_clock")
    peers = [e for e in events if not e["probe"]]
    ws, first = peers[2]["wsNextMs"], peers[3]["ms"]
    last, ready = peers[-1]["ms"], peers[-1]["readyMs"]
    configs = [x for x in rows if x["stage"] == "config" and ws <= x["start"] and x["end"] <= first]
    offers = [x for x in rows if x["stage"] == "offer" and last <= x["start"] and x["end"] <= ready]
    if len(configs) != 1 or len(offers) != 1:
        return dict(signaling="unbound")
    c, o = configs[0], offers[0]
    return dict(signaling="measured", ws_to_config=c["start"]-ws,
                config_to_first_byte=c["first"]-c["start"], config_body=c["end"]-c["first"],
                config_to_description=first-c["end"], description_to_offer=o["start"]-last,
                offer_to_first_byte=o["first"]-o["start"], offer_body=o["end"]-o["first"],
                answer_to_ready=ready-o["end"])


def intervals(plans, tables, results, records, frames):
    rows = []
    for p, run, v, w, f in zip(plans, tables["runs"], results, records, frames, strict=True):
        payload = w.get("result") or {}
        events = payload.get("eventTrace")
        if p["case"] == "held":
            if f["slot"] != p["slot"] or v["slot"] != p["slot"] or run["slot"] != p["slot"]:
                raise ValueError("Mismatched retained peer")
            retained = (f["evidence"] == "steady" and f["players"] == 1 and not v["issues"]
                        and run["status"] == "ok" and run["released"] is True)
            row = {k: p[k] for k in ("slot", "case", "arm", "phase")}
            row.update(status=run["status"], interval_status="retained" if retained else "unverified")
        else:
            row = timeline(p, run, v, events, {k: str(x) for k, x in f.items()})
        if row["interval_status"] in ("ok", "retained"):
            row.update(check_clock(payload.get("signaling"), events, p["case"]))
        rows.append(row)
    return rows


def verified(source, path, *, complete=True):
    plans = schedule(path)
    if schedule(source / "plan.csv") != plans:
        raise ValueError("Schedule mismatch")
    raw = (source / "ab.jsonl").read_bytes()
    records = [json.loads(l) for l in raw.splitlines()]
    keys = [w.get("key") for w in records]
    if (not 0 < len(records) <= len(plans) or (complete and len(records) != len(plans))
            or any(type(k) is not str or not re.fullmatch("[a-f0-9]{12}", k) for k in keys)
            or len(keys) != len(set(keys))):
        raise ValueError("Bad verified trial positions")
    plans = plans[:len(records)]
    for key, name in (("runner","run_flash.py"), ("controller","port94c.py"),
                      ("harness","port.cjs"), ("relay_probe","sealed/rtc_relay_upgrade.cjs"),
                      ("handoff_probe","sealed/rtc_handoff_probe.cjs"), ("sha256","B.zip")):
        f = source/name
        if f.is_symlink() or {p[key] for p in plans} != {digest(f)}:
            raise ValueError("Unregistered input "+key)
    tables = audit(source, plans, "WLAN")
    if raw != (source / "ab.jsonl").read_bytes():
        raise ValueError("Measurements changed during analysis")
    rows = []
    for p, w, r in zip(plans, records, tables["runs"], strict=True):
        enabled = p["arm"] == "B"
        payload = w.get("result") or {}
        settings = payload.get("transport") or {}
        if (p["path_proof"] != "1" or type(w.get("path_proof")) is not int or w["path_proof"] != 1
                or type(w.get("verified_release")) is not int or w["verified_release"] != int(enabled)
                or w.get("case") != p["case"] or w.get("variant") != p["config"]
                or any(p[k] != w.get(k) for k in ("harness", "relay_probe", "handoff_probe"))):
            raise ValueError("Unexpected proof, switch or observer")
        events = payload.get("eventTrace")
        partial = source / (r["run"] + ".partial")
        if not events and partial.is_file() and not partial.is_symlink():
            events = json.loads(partial.read_bytes()).get("events")
        v = inspect_retirement(events, p["case"], enabled)
        if (settings.get("verified_release", False) is not enabled
                or settings.get("standby_release", False) is not enabled
                or settings.get("relay_recovery") is not True):
            v["issues"] = (v["issues"]+"|server_setting").lstrip("|")
        if (r["status"] != "ok" or r.get("route_ok") != 1 or r.get("released") is not True
                or r.get("wake_status") != "on_time" or r.get("questions") != 3
                or r.get("head_tail") != 3):
            v["issues"] = (v["issues"]+"|incomplete_session").lstrip("|")
        r.update(recovery_case=p["case"], recovery_issues=v["issues"], recovery_ms=v.get("recovery_ms"),
                 path_enabled=1, path_checked=v.get("checked"), path_accepted=v.get("accepted"),
                 path_retained=v.get("retained"), path_gap_ms=v.get("path_callback_gap_ms"),
                 release_case="verified" if enabled else "normal", release_confirmed=v.get("confirmed"),
                 release_ack_ms=v.get("ack_ms"), release_visible_ms=v.get("visible_ms"),
                 release_retry_ms=v.get("retry_ms"), release_present_ms=v.get("presentation_gap_ms"))
        rows.append(dict(slot=p["slot"], case=p["case"], arm=p["arm"], **v))
    if len(rows) > 8 and any(v["issues"] for v in rows[:8]):
        raise ValueError("Incomplete verified diagnostics")
    return tables, rows, records
