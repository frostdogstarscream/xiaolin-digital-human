"""Registered early path observation for first-window TCP pacing on the isolated build."""
import argparse
import csv
import json
from pathlib import Path
import re

import rtc_voice_continuity as voice
from rtc_voice_experiment import audit

PLAN = "0cf41c2b259661fdbb0eb0b8fec79a2de47cff9a5c69df067b40c68cb86d00c7"
ROOT = voice.BASE + "qwen-realtime-v2/"
ROUTES = {"ordinary": 1, "relay": 2, "relay_tcp": 3, "calibrated": 3, "calibrated_rate": 3}
FIELDS = ("initial_route", "initial_early", "initial_applied", "initial_report_frames")


def registered(source, path, reference):
    body = path.read_bytes()
    if voice.sha(body) != PLAN or (source / "plan.csv").read_bytes() != body:
        raise ValueError("Unregistered early route plan")
    schedule = list(csv.DictReader(body.decode("utf8").splitlines()))
    if voice.sha(reference.read_bytes()) != voice.REFERENCE:
        raise ValueError("Mismatched D source")
    _, original = voice.archive(reference)
    archive = source / "B.zip"
    build, payload = voice.archive(archive)
    js = payload[ROOT+"rtc_transport.js"]
    functions = re.findall(rb"^function initialReporter\(pc,channel,session,owned,.*?^\}", js, re.M|re.S)
    if (len(functions) != 1 or build != (source / "B.id").read_text("ascii").strip()
            or payload[ROOT+"rtc_transport.py"] != (source/"sealed/rtc_transport.py").read_bytes()):
        raise ValueError("Inconsistent transport build")
    pins = {role: voice.sha((source/file).read_bytes()) for role,file in (
        ("sha256","B.zip"), ("harness","port.cjs"), ("controller","port94c.py"),
        ("runner","run_flash.py"), ("link_supervisor","sealed/rtc_link_group.py"),
        ("transport_sha256","sealed/rtc_transport.py"), ("question_file","sealed/peizong_voice_test.cjs"),
        ("browser_file","sealed/rtc_trial_browser.cjs"))}
    pins.update(build=build, reporter=voice.sha(functions[0]), watch=voice.watch_hash(payload[voice.SCRIPT]))
    if (pins["reporter"] != (source/"sealed/reporter.sha256").read_text("ascii")
            or any(p[k] != v for p in schedule for k,v in pins.items())):
        raise ValueError("Instrument or scenario mismatch")
    return schedule, voice.overlay(original, payload), (voice.sha(js), voice.sha(payload[voice.SCRIPT]))


def first_report(samples, mode, early):
    if not samples:
        return {"initial_result": "absent"}
    expect = ROUTES[mode]
    route, active, applied, frames = initial = tuple(samples[0].get(k) for k in FIELDS)
    for sample in samples:
        if any(type(sample.get(k)) is not int or sample[k] < 0 for k in
               (*FIELDS,"route_id","tcp_sliced_frames","sent_frames","nack_requests","history_misses")):
            return {"initial_result": "incomplete"}
        if tuple(sample[k] for k in FIELDS) != initial or sample["route_id"] != expect:
            return {"initial_result": "changed"}
        if (sample["tcp_sliced_frames"] > sample["sent_frames"]
                or (expect != 3 and sample["tcp_sliced_frames"])
                or sample["history_misses"] > sample["nack_requests"]):
            return {"initial_result": "counters"}
    first = samples[0]
    sliced = first["tcp_sliced_frames"]
    reason = "measured"
    if not first["sent_frames"] or active != int(early) or frames >= 40 or frames > first["sent_frames"]:
        reason = "gate"
    elif applied != int(early and route == 3) or sliced and not applied:
        reason = "unexpected"
    elif not route:
        reason = "unverified"
    elif route != expect:
        reason = "mismatch"
    elif applied and not sliced:
        reason = "unused"
    elif sliced > first["sent_frames"] - frames:
        reason = "counters"
    return dict(initial_result=reason, initial_route=route, initial_early=active, initial_applied=applied,
                initial_report_frames=frames, initial_sliced=sliced, initial_sent=first["sent_frames"],
                initial_requests=first["nack_requests"], initial_misses=first["history_misses"])


def verify_summary(row, enabled):
    """Recheck public first-window evidence before same-build comparisons."""
    keys = ("initial_route", "initial_early", "initial_applied", "initial_report_frames",
            "initial_sliced", "initial_sent", "initial_requests", "initial_misses",
            "sliced", "nack_requests", "missed", "windows")
    if (row.get("initial_result") != "measured" or row.get("mode") not in ROUTES
            or row.get("margin_enabled") != "False" or row.get("early_enabled") == "True"
            or row.get("relay_start") or row.get("repair_meter")
            or any(not re.fullmatch("[0-9]{1,14}", row.get(k) or "") for k in keys)):
        raise ValueError("Missing initial route evidence")
    route, early, applied, frames, sliced, sent, requests, misses, total, nack, lost, windows = (
        int(row[k]) for k in keys)
    if (route != ROUTES[row["mode"]] or early != int(enabled) or applied != int(enabled and route == 3)
            or frames >= 40 or not sent or not windows or sliced > sent - frames or sliced > total
            or int(sliced > 0) != applied or (route != 3 and total)
            or not misses <= requests <= nack or not misses <= lost <= nack):
        raise ValueError("Contradictory initial route evidence")


def analyze(source, path, reference, *, complete=True):
    schedule, patch, scripts = registered(source,path,reference)
    attempts = [json.loads(line) for line in (source/"ab.jsonl").read_bytes().splitlines()]
    ids = [r.get("key") for r in attempts]
    if (not 0 < len(ids) <= len(schedule) or complete and len(ids) != len(schedule)
            or any(not isinstance(k,str) or not re.fullmatch("[a-f0-9]{12}",k) for k in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("Expected unique ordered early route attempts")
    used = schedule[:len(ids)]
    tables = audit(source, used, "WLAN")
    for p,w,row,check in zip(used,attempts,tables["runs"],tables["checks"],strict=True):
        mode = p["initial_mode"]
        if mode != ("observe" if p["arm"]=="A" else "early") or w.get("initial_mode") != mode or w.get("files") != patch:
            raise ValueError("Unexpected early route arm or files")
        stats = w.get("stats") or {}
        result = w.get("result") or {}
        transport = result.get("transport") or {}
        samples = stats.get("media") or []
        data = first_report(samples, p["mode"], mode == "early")
        if (stats.get("initial_mode") != mode or transport.get("initial_route") != mode
                or transport.get("slice_tcp") is not True):
            data["initial_result"] = "runtime_switch"
        if (result.get("reporterHash") != p["reporter"] or result.get("monitorHash") != p["watch"]
                or (stats.get("reporter_source"),stats.get("monitor_source")) != scripts):
            data["initial_result"] = "instrument"
        if stats.get("scoped_log") is not True or stats.get("legacy_log") is not False:
            data["initial_result"] = "storage"
        if row["windows"] != len(samples):
            data["initial_result"] = "coverage"
        row.update(data)
        if row["status"] == "ok" and data["initial_result"] != "measured":
            row["status"] = "initial_review"
            check["reason"] = "initial_" + data["initial_result"]
    if len(used)>10 and any(x["status"]!="ok" for x in tables["runs"][:10]):
        raise ValueError("Require ten verified diagnostic runs")
    return tables


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    for key in ("source", "plan", "reference", "dest"):
        cli.add_argument(key,type=Path)
    args=cli.parse_args()
    voice.write_tables(analyze(args.source,args.plan,args.reference),args.dest)
