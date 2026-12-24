"""Confirm the selected Opus worker at both launch and every feedback interval."""
import hashlib
import json
from rtc_allocation_summary import audit_heap
from rtc_voice_experiment import audit


def verify_opus(plan, raw, harness):
    arm = plan.get("arm")
    mode = plan.get("mode")
    state = raw.get("stats", {})
    if (arm not in ("A", "B") or plan.get("config") != "b4slice"
            or mode not in ("ordinary", "calibrated", "extended", "memory")
            or plan.get("harness") != harness or raw.get("harness") != harness
            or plan.get("opus_worker") != ("control" if arm == "A" else "guard")):
        raise ValueError("Unexpected Opus group")
    windows = state.get("media", [])
    same = sum(type(w.get("opus_arm")) is int and w.get("opus_arm") == int(arm == "B")
               for w in windows)
    trace = mode == "memory"
    good = (state.get("opus_worker") == plan["opus_worker"]
            and state.get("ram_trace") is trace and (trace or state.get("allocations") == [])
            and len(windows) > 0 and same == len(windows))
    return dict(opus_result=plan["opus_worker"] if good else "mismatch", opus_windows=same,
                opus_traced=state.get("ram_trace"))


def audit_opus(source, plans):
    tracing = [s["mode"] == "memory" for s in plans]
    if not plans or any(tracing) != all(tracing):
        raise ValueError("Separate traced from normal runs")
    tables = audit_heap(source, plans) if all(tracing) else audit(source, plans, "WLAN")
    attempts = [json.loads(s) for s in (source / "ab.jsonl").read_bytes().splitlines()]
    harness = hashlib.sha256((source / "port.cjs").read_bytes()).hexdigest()
    for plan, run, raw in zip(plans, tables["runs"], attempts, strict=True):
        run.update(verify_opus(plan, raw, harness))
        if run["status"] == "ok" and (run["opus_result"] == "mismatch"
                                     or run["opus_windows"] != run["windows"]):
            run["status"] = "opus_review"
    return tables
