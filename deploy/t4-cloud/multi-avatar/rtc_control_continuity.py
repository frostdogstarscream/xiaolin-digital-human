"""Check the integrated workbench build without changing the locked monitoring trial."""
import argparse
import csv
import json
from pathlib import Path
import re

import rtc_voice_continuity as voice
from rtc_voice_experiment import audit

PLAN = "fa1222f57addbf13805f0ccf4c24f263e547bdf41c7e3722ec49c949bb4657cc"
PREFIX = voice.BASE + "qwen-realtime-v2/"
CHANGE = {PREFIX + name for name in (
    "demo.js", "gateway50.py", "log_writer.py", "fay_bridge.py", "voice_engine.py", "capabilities.py")}
PAGE = PREFIX + "demo.js"


def panel_hash(script):
    source = script.replace(b"\r\n", b"\n")
    found = re.findall(rb"^async function refreshCapabilities\(\)\{.*?^\}", source, re.M | re.S)
    if len(found) != 1:
        raise ValueError("Missing or ambiguous workbench binding")
    return voice.sha(found[0])


def compare(a, b):
    if a.keys() != b.keys() or {k for k in a if a[k] != b[k]} != CHANGE:
        raise ValueError("Unexpected workbench delta")
    if panel_hash(a[PAGE]) == panel_hash(b[PAGE]):
        raise ValueError("Workbench arms are indistinguishable")


def registered(source, path, reference):
    body = path.read_bytes()
    if voice.sha(body) != PLAN or body != (source / "plan.csv").read_bytes():
        raise ValueError("Unregistered workbench plan")
    plan = list(csv.DictReader(body.decode("utf-8").splitlines()))
    if voice.sha(reference.read_bytes()) != voice.REFERENCE:
        raise ValueError("Unknown D reference")
    _, base = voice.archive(reference)
    common = {key: voice.sha((source / name).read_bytes()) for key, name in (
        ("question_file", "sealed/peizong_voice_test.cjs"), ("browser_file", "sealed/rtc_trial_browser.cjs"),
        ("runner", "run_flash.py"), ("controller", "port94c.py"), ("harness", "port.cjs"),
        ("link_supervisor", "sealed/rtc_link_group.py"), ("transport_sha256", "sealed/rtc_transport.py"))}
    patches, scripts, archives = {}, {}, {}
    for arm in "AB":
        package = source / (arm + ".zip")
        build, data = voice.archive(package)
        expected = dict(common, sha256=voice.sha(package.read_bytes()), build=build,
                        panel=panel_hash(data[PAGE]), watch=voice.watch_hash(data[voice.SCRIPT]),
                        scoped_log=str(int(arm == "B")))
        if (build != (source / (arm + ".id")).read_text("ascii").strip()
                or voice.sha(data[PREFIX+"rtc_transport.py"]) != common["transport_sha256"]
                or expected["panel"] != (source/"sealed"/("panel"+arm+".sha256")).read_text("ascii")
                or any(row[k] != v for row in plan if row["arm"] == arm for k, v in expected.items())):
            raise ValueError("Workbench evidence differs from schedule")
        patches[arm] = voice.overlay(base, data)
        archives[arm] = data
        scripts[arm] = (voice.sha(data[PAGE]), voice.sha(data[voice.SCRIPT]))
    compare(archives["A"], archives["B"])
    return plan, patches, scripts


def identity(plan, result, stats, scripts):
    if result.get("panelHash") != plan["panel"] or result.get("monitorHash") != plan["watch"]:
        return "browser"
    if (stats.get("panel_source"), stats.get("monitor_source")) != scripts:
        return "server"
    scoped = plan["arm"] == "B"
    if stats.get("scoped_log") is not scoped or stats.get("legacy_log") is not (not scoped):
        return "storage"
    return "verified"


def analyze(source, path, reference, *, complete=True):
    plan, patches, scripts = registered(source, path, reference)
    attempts = [json.loads(line) for line in (source/"ab.jsonl").read_bytes().splitlines()]
    ids = [a.get("key") for a in attempts]
    if (not 0 < len(ids) <= len(plan) or complete and len(ids) != len(plan)
            or any(not isinstance(k, str) or not re.fullmatch("[0-9a-f]{12}", k) for k in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("Expected unique ordered workbench attempts")
    used = plan[:len(ids)]
    tables = audit(source, used, "WLAN", separate_archives=True)
    interruptions = tables["interruptions"] = []
    for p, w, row, check in zip(used, attempts, tables["runs"], tables["checks"], strict=True):
        arm = p["arm"]
        if w.get("poll_arm") != arm or w.get("files") != patches[arm]:
            raise ValueError("Unexpected workbench arm at " + p["slot"])
        result = w.get("result") or {}
        reason = voice.evidence(p["mode"], result)
        verify = identity(p, result, w.get("stats") or {}, scripts[arm])
        if reason == "measured" and (row["gaps"] != 0 or row["errors"] != 0
                                     or row["aligned"] != row["speech"] or not row["speech"]):
            reason = "alignment"
        row.update(voice_check=reason, control_check=verify)
        if (reason != "measured" or verify != "verified") and row["status"] == "ok":
            row["status"] = "control_review"
            check["reason"] = "control_" + (verify if verify != "verified" else reason)
        if row["status"] == "ok":
            pairs = zip(result["interruptMs"], result["probe"]["residualMs"], strict=True)
            for n, (ack, residual) in enumerate(pairs, 1):
                interruptions.append(dict(run=row["run"], slot=p["slot"], arm=arm, mode=p["mode"],
                                          ordinal=n, ack_ms=ack, residual_ms=residual))
    if len(used) > 4 and any(x["status"] != "ok" for x in tables["runs"][:4]):
        raise ValueError("Workbench run requires all four probes")
    return tables


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "plan", "reference", "dest"):
        cli.add_argument(key, type=Path)
    args = cli.parse_args()
    data = analyze(args.source, args.plan, args.reference)
    voice.write_tables(data, args.dest)
