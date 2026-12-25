"""Audit a standby switch using only clocks from the same browser document.

The browser candidate is an observation, not proof of the nominated pair.
Do not count it as a successful check or as completed TURN allocation.
"""
import argparse
import csv
import json
from pathlib import Path

from rtc_candidate_order import evidence
from rtc_relay_audit import measure_handoff, verify


COLUMNS = ("slot", "phase", "arm", "case", "status", "interval_status", "candidate",
           "present_to_close", "close_to_ws", "ws_to_description", "retry",
           "description_to_ready", "ready_to_present", "present_gap", "callback_gap",
           "request_to_receipt", "close_to_receipt", "receipt_to_ws",
           "description_to_candidate", "candidate_to_ready")


def time_ms(v):
    if type(v) is not int or v < 0:
        raise ValueError("clock")
    return v


def timeline(plan, run, result, peer_events, frames):
    """Do not combine the receipt time with the simultaneous media shutdown."""
    if (len({v["slot"] for v in (plan, run, result, frames)}) != 1
            or plan["case"] != result["case"] or plan["arm"] != run["arm"]
            or plan["arm"] not in ("A", "B")
            or plan["case"] not in ("recover", "direct", "rollback")):
        raise ValueError("Mismatched slots")
    row = {k: plan[k] for k in ("slot", "phase", "arm", "case")}
    row.update(status=run["status"], interval_status="unverified", candidate="unverified")
    if (result["issues"] or result["handoff_issue"] or run["status"] != "ok"
            or type(run["route_ok"]) is not int or run["route_ok"] != 1 or run.get("released") is not True
            or frames["evidence"] != "handoff" or frames["transition_ok"] != "1"
            or frames["status_ok"] != "1"):
        return row
    accelerated = plan["arm"] == "B"
    if not isinstance(peer_events, list) or any(not isinstance(x, dict) for x in peer_events):
        return row
    players = [p for p in peer_events if p.get("probe") is False]
    rollback = plan["case"] == "rollback"
    if len(players) != (5 if rollback else 4):
        return row
    old, first, new = players[2], players[3], players[-1]
    target = {"recover": "udp", "direct": "prflx", "rollback": "tcp"}[plan["case"]]
    if (old.get("selected") != "tcp" or new.get("selected") != target or target != result["final_route"]
            or (first.get("injected", False) is not rollback)
            or new.get("injected")):
        return row
    # Check the observer boundary against both the independent frame export
    # and the verified handoff. Preserve a failed check without inventing zeros.
    try:
        start = time_ms(old["lastPresent"])
        close = time_ms(old["closedMs"])
        ws = time_ms(old["wsNextMs"])
        desc = time_ms(first["ms"])
        final = time_ms(new["ms"])
        ready = time_ms(new["readyMs"])
        end = time_ms(new["firstPresent"])
        if not start <= close <= ws <= desc <= final <= ready <= end:
            return row
        if not (time_ms(old["frameMs"]) <= time_ms(old["lastCallback"]) <= close
                and ready <= time_ms(new["firstCallback"])):
            return row
        if rollback and not desc <= time_ms(first["closedMs"]) <= final:
            return row
        points = (("old_last_ms", start), ("closed_ms", close),
                  ("first_description_ms", desc), ("final_description_ms", final),
                  ("ready_ms", ready), ("first_present_ms", end),
                  ("callback_ms", time_ms(new["firstCallback"])), ("gap_ms", end-start))
        if any(str(t) != frames[k] for k, t in points):
            row["interval_status"] = "frame_mismatch"
            return row
        receipt = {}
        if accelerated:
            request = time_ms(old["releaseMs"])
            ack = time_ms(old["ackMs"])
            if not request <= close <= ack <= ws:
                return row
            receipt = dict(request_to_receipt=ack-request, close_to_receipt=ack-close,
                           receipt_to_ws=ws-ack)
        proof = measure_handoff(peer_events, accelerated)
        if proof["handoff_issue"] or any(result[k] != v for k, v in proof.items()):
            return row
    except (KeyError, TypeError, ValueError):
        return row

    row.update(present_to_close=close-start, close_to_ws=ws-close, ws_to_description=desc-ws,
               retry=final-desc, description_to_ready=ready-final, ready_to_present=end-ready,
               present_gap=end-start, callback_gap=proof["visible_ms"],
               interval_status="ok", **receipt)
    if rollback:
        row["candidate"] = "no_udp_expected"
        return row
    field = "allocatedMs" if plan["case"] == "recover" else "reflexiveMs"
    candidate = new.get(field)
    if candidate is None:
        row["candidate"] = "missing"
    elif type(candidate) is not int or not final <= candidate <= ready:
        row["candidate"] = "outside"
    else:
        row.update(candidate=field, description_to_candidate=candidate-final,
                   candidate_to_ready=ready-candidate)
    return row


def analyze(source, locked, handoffs):
    slots = evidence(source, locked, 492)
    raw = (source / "ab.jsonl").read_bytes()
    tables, verified = verify(source, slots, handoff=True)
    if raw != (source / "ab.jsonl").read_bytes():
        raise ValueError("Trial changed during audit")
    records = [json.loads(line) for line in raw.splitlines()]
    with handoffs.open(encoding="utf-8-sig", newline="") as stream:
        frames = list(csv.DictReader(stream))
    return [timeline(p, r, v, (entry.get("result") or {}).get("eventTrace"), f)
            for p, r, v, entry, f in zip(slots, tables["runs"], verified, records, frames, strict=True)]


def export(source, locked, handoffs, output):
    rows = analyze(source, locked, handoffs)
    with output.open("x", encoding="utf8", newline="") as stream:
        writer = csv.DictWriter(stream, COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "locked", "handoffs", "output"):
        parser.add_argument(key, type=Path)
    export(**vars(parser.parse_args()))
