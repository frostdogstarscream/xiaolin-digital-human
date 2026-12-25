"""Audit wake notifications and sound-meter observations on one browser clock."""
from collections import defaultdict
from statistics import median


def _ms(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("invalid wake clock or count")
    return value


def measure(sample):
    """The meter observes audible samples, not physical speaker output."""
    play, first, second, done, check, count = (
        _ms(sample.get(k)) for k in
        ("playMs", "firstMs", "secondMs", "doneMs", "checkedMs", "countAtCheck")
    )
    if second is not None and (first is None or first > second):
        raise ValueError("meter sequence")
    if done is not None and check is not None and check < done:
        raise ValueError("check before completion")
    if count is not None and check is not None:
        for index, stamp in enumerate((first, second), 1):
            if count >= index:
                if stamp is None or stamp > check:
                    raise ValueError("missing or future event at check")
            elif stamp is not None and stamp < check:
                raise ValueError("unaccounted event before check")
    delta = first - done if None not in (first, done) else None
    margin = check - second if None not in (check, second) else None
    return dict(play_ms=play, first_ms=first, second_ms=second, done_ms=done,
                checked_ms=check, count_at_check=count, first_minus_done_ms=delta,
                check_minus_second_ms=margin,
                sequence="missing" if delta is None else
                         "before" if delta < 0 else "after" if delta > 0 else "tie")


def extract(plan, tables):
    """Join once by the audited run identity. Do not pool repeated wakes."""
    records = defaultdict(list)
    for sample in tables["wake"]:
        records[sample["run"]].append(sample)
    seen, slots, result = set(), set(), []
    for p, r in zip(plan, tables["runs"], strict=True):
        identity = r["run"]
        if not identity or identity in seen or p["slot"] in slots:
            raise ValueError("duplicate or missing wake identity")
        if any(p[k] != r[k] for k in ("slot", "arm", "mode", "block", "build")):
            raise ValueError("schedule mismatch")
        seen.add(identity)
        slots.add(p["slot"])
        values = records.get(identity, [])
        if len(values) > 1 or values and (type(values[0]["sample"]) is not int or values[0]["sample"] != 1):
            raise ValueError("ambiguous wake sample")
        row = measure(values[0] if values else {})
        verdict = r.get("wake_status") or "unknown"
        if verdict == "on_time" and (row["count_at_check"] is None or row["count_at_check"] < 2
                                     or row["check_minus_second_ms"] is None):
            raise ValueError("unsupported on-time verdict")
        result.append(dict(slot=p["slot"], phase=p["phase"], mode=p["mode"],
                           arm=p["arm"], position=int(p["position"]), verdict=verdict,
                           admitted=int(r["status"] == "ok" and r.get("integration", "measured") == "measured"),
                           **row))
    if not set(records) <= seen:
        raise ValueError("foreign wake sample")
    return result


def summarize(rows):
    groups = defaultdict(list)
    seen = set()
    for r in rows:
        if r["slot"] in seen:
            raise ValueError("repeated slot")
        seen.add(r["slot"])
        groups[r["phase"], r["mode"], r["arm"]].append(r)
    result = []
    for (phase, mode, arm), items in groups.items():
        offsets = sorted(x["first_minus_done_ms"] for x in items if x["first_minus_done_ms"] is not None)
        margins = [x["check_minus_second_ms"] for x in items if x["check_minus_second_ms"] is not None]
        counts = {k: sum(x["sequence"] == k for x in items) for k in ("before", "tie", "after", "missing")}
        result.append(dict(
            phase=phase, mode=mode, arm=arm, attempts=len(items), **counts,
            admitted=sum(x["admitted"] for x in items),
            not_on_time=sum(x["verdict"] != "on_time" for x in items),
            insufficient=sum(x["count_at_check"] is not None and x["count_at_check"] < 2 for x in items),
            unknown_count=sum(x["count_at_check"] is None for x in items),
            delta_n=len(offsets), delta_median_ms=median(offsets) if offsets else None,
            delta_p95_ms=offsets[(95*len(offsets)+99)//100-1] if offsets else None,
            delta_peak_ms=max(offsets, default=None), margin_n=len(margins),
            margin_min_ms=min(margins, default=None)))
    return result
