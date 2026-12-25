"""Locked, two-package regression of the Flash voice interaction scenarios."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import zipfile

from rtc_trial_dataset import wake_verdict, write_tables
from rtc_voice_experiment import audit

PLAN = "221f2eb1235953d25164cabefad3c8ad406535f75dedef13e03ca5a958b57f9a"
REFERENCE = "674e9892ccbedbf706e2c7c8a6f38668ba912cf2f8cc66c0c33ce2b3bac887b7"
BASE = "avatar-2d/experiments/"
SCRIPT = BASE + "qwen-realtime-v2/performance_monitor.js"
# Observed voice plays, welcomes, commanded or direct interruptions, follow-ups, direct questions.
COUNTS = {"ordinary": (6, 1, 0, 0, 0), "barge": (9, 1, 3, 3, 3),
          "dialogue": (14, 2, 4, 3, 0), "long": (4, 1, 0, 0, 0), "idle": (6, 2, 0, 0, 0)}


def sha(content):
    return hashlib.sha256(content).hexdigest()


def archive(path):
    with zipfile.ZipFile(path) as z:
        manifest = z.read("SHA256SUMS")
        items = [line.split("  ", 1) for line in manifest.decode("utf-8").splitlines()]
        names = {k for _, k in items}
        if (len(names) != len(items) or len(z.namelist()) != len(names) + 1
                or set(z.namelist()) != names | {"SHA256SUMS"}):
            raise ValueError("Unexpected archive entry")
        data = {name: z.read(name) for name in names}
        if any(sha(data[name]) != digest for digest, name in items):
            raise ValueError("Archive digest mismatch")
        return sha(manifest)[:12], {k: v.replace(b"\r\n", b"\n") for k, v in data.items()}


def watch_hash(script):
    fn = re.search(rb"^  (function watch\(demo,video,label,onStall\).*?^  })$", script, re.S | re.M)
    if not fn:
        raise ValueError("Missing monitor binding")
    return sha(fn[1])


def overlay(base, data):
    if not base.keys() <= data.keys():
        raise ValueError("Reference file removed")
    delta = {name: sha(body) for name, body in data.items() if body != base.get(name)}
    if any(not k.startswith(BASE) or ".." in k.split("/") for k in delta):
        raise ValueError("Unexpected patch location")
    return {k[len(BASE):]: v for k, v in delta.items()}


def registered(source, path, reference):
    if sha(path.read_bytes()) != PLAN or path.read_bytes() != (source / "plan.csv").read_bytes():
        raise ValueError("Unregistered voice plan")
    with path.open(encoding="utf-8", newline="") as f:
        plan = list(csv.DictReader(f))
    if sha(reference.read_bytes()) != REFERENCE:
        raise ValueError("Unexpected D reference")
    _, base = archive(reference)
    hashes = {key: sha((source / name).read_bytes()) for key, name in (
        ("question_file", "sealed/peizong_voice_test.cjs"), ("browser_file", "sealed/rtc_trial_browser.cjs"),
        ("runner", "run_flash.py"), ("controller", "port94c.py"), ("harness", "port.cjs"),
        ("link_supervisor", "sealed/rtc_link_group.py"), ("transport_sha256", "sealed/rtc_transport.py"))}
    patches, scripts, archives = {}, {}, {}
    for arm in "AB":
        package = source / (arm + ".zip")
        build, data = archive(package)
        expected = dict(hashes, sha256=sha(package.read_bytes()), build=build, watch=watch_hash(data[SCRIPT]))
        if (build != (source / (arm + ".id")).read_text("ascii").strip()
                or any(row[k] != v for row in plan if row["arm"] == arm for k, v in expected.items())
                or sha(data[BASE + "qwen-realtime-v2/rtc_transport.py"]) != hashes["transport_sha256"]):
            raise ValueError("Voice run files differ from schedule")
        patches[arm] = overlay(base, data)
        archives[arm] = data
        scripts[arm] = sha(data[SCRIPT])
    a, b = archives["A"], archives["B"]
    if a.keys() != b.keys() or {k for k in a if a[k] != b[k]} != {SCRIPT}:
        raise ValueError("Only the observer may differ")
    return plan, patches, scripts


def timings(values, count, *, positive):
    return (isinstance(values, list) and len(values) == count
            and all(type(n) is int and int(positive) <= n <= 120000 for n in values))


def evidence(mode, result):
    """Recheck the full speech path independently of summary frame rates."""
    voice, welcomes, stops, followups, questions = COUNTS[mode]
    if not isinstance(result, dict) or not result:
        return "incomplete"
    probe = result.get("probe") or {}
    lifecycle = result.get("lifecycle") or {}
    turns = result.get("turns")
    if (not isinstance(turns, list) or len(turns) != voice
            or any(not isinstance(t, dict) or type(t.get("firstMs")) not in (float, int)
                   or not 0 < t["firstMs"] < 120000 for t in turns)
            or any(result.get(k) != voice for k in ("remoteAudio", "meteredVoice"))
            or result.get("meteredPlays") != voice + welcomes
            or any(not isinstance(result.get(k), list) or len(result[k]) != voice
                   for k in ("input", "shapes", "parts"))
            or result.get("shortInputs") != [] or result.get("timingGaps") != []):
        return "voice"
    if not isinstance(probe, dict):
        return "welcome"
    traces = probe.get("wakeTrace")
    if (not isinstance(traces, list) or len(traces) != welcomes
            or type(probe.get("wakeChecks")) is not int or probe["wakeChecks"] != welcomes
            or not timings(probe.get("wakeMs"), welcomes, positive=True)
            or any(not isinstance(sample, dict) or wake_verdict(sample, []) != "on_time"
                   for sample in traces)):
        return "welcome"
    if (not timings(result.get("interruptMs"), stops, positive=True)
            or not timings(probe.get("residualMs"), stops, positive=False)):
        return "interrupt"
    if not isinstance(lifecycle, dict) or any(type(lifecycle.get(k, 0)) is not int or lifecycle.get(k, 0) != expected
           for k, expected in (("command_followups", followups), ("direct_questions", questions))):
        return "followup"
    return "measured"


def analyze(source, path, reference, *, complete=True):
    plan, patches, scripts = registered(source, path, reference)
    attempts = [json.loads(line) for line in (source / "ab.jsonl").read_bytes().splitlines()]
    keys = [r.get("key") for r in attempts]
    if (not 0 < len(keys) <= len(plan) or (complete and len(keys) != len(plan))
            or any(not isinstance(k, str) or not re.fullmatch("[0-9a-f]{12}", k) for k in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError("Expected unique ordered voice attempts")
    used = plan[:len(attempts)]
    tables = audit(source, used, "WLAN", separate_archives=True)
    interruptions = tables["interruptions"] = []
    for p, w, row, check in zip(used, attempts, tables["runs"], tables["checks"], strict=True):
        arm = p["arm"]
        if w.get("poll_arm") != arm or w.get("files") != patches[arm]:
            raise ValueError("Wrong archive or order at " + p["slot"])
        result = w.get("result") or {}
        reason = evidence(p["mode"], result)
        verified = (result.get("monitorHash") == p["watch"]
                    and (w.get("stats") or {}).get("monitor_source") == scripts[arm])
        if reason == "measured" and not verified:
            reason = "identity"
        if reason == "measured" and (row["gaps"] != 0 or row["errors"] != 0
                                     or row["aligned"] != row["speech"] or not row["speech"]):
            reason = "alignment"
        # The fast stop path can bypass voice_stops. Browser acks count interruptions.
        voice_stops = (result.get("lifecycle") or {}).get("voice_stops", 0) if result else None
        row.update(voice_check=reason, verified_monitor=int(verified),
                   voice_stops=voice_stops if type(voice_stops) is int else None)
        if reason != "measured" and row["status"] == "ok":
            row["status"] = "continuity_review"
            check["reason"] = "voice_" + reason
        if reason == "measured" and row["status"] == "ok":
            for n, (ack, residual) in enumerate(zip(result["interruptMs"], result["probe"]["residualMs"],
                                                    strict=True), 1):
                interruptions.append(dict(run=row["run"], slot=p["slot"], arm=arm, mode=p["mode"],
                                          ordinal=n, ack_ms=ack, residual_ms=residual))
    if len(used) > 4 and any(x["status"] != "ok" for x in tables["runs"][:4]):
        raise ValueError("Voice regression requires four valid probes")
    return tables


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "plan", "reference", "dest"):
        cli.add_argument(key, type=Path)
    cli.add_argument("--partial", action="store_true")
    args = cli.parse_args()
    write_tables(analyze(args.source, args.plan, args.reference, complete=not args.partial), args.dest)
