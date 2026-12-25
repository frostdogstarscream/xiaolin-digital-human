"""Cross-check isolated receiver diagnostics without overriding media verdicts."""
from rtc_rate_exposure import blocks

# Rounded wall times involve independent JavaScript callbacks on the same page.
# A larger deviation stays flagged for review, including main-thread stalls.
WAKE_TOLERANCE = 10
TIMES = ("firstMs", "secondMs", "doneMs")


def _valid_ms(n):
    return type(n) is int and 0 <= n <= 8000


def wake_evidence(sample, diagnostic, enabled):
    """Corroborate the existing wake sample, never extend its deadline."""
    result = dict(delivery="missing", diagnostics=None, delta_ms=None,
                  first_ms=None, second_ms=None, done_ms=None, after_done_ms=None)
    if not enabled:
        result["delivery"] = "off" if diagnostic is None else "unexpected"
        return result
    if not isinstance(diagnostic, dict) or not isinstance(diagnostic.get("events"), list):
        return result
    events = diagnostic["events"]
    result["diagnostics"] = len(events)
    if (len(events) != 1 or type(diagnostic.get("dropped")) is not int
            or diagnostic["dropped"] != 0 or "pending" not in diagnostic
            or diagnostic["pending"] is not None):
        return result
    item = events[0]
    if (not isinstance(item, dict) or item.get("reason") != "observed"
            or not isinstance(sample, list) or len(sample) != 1
            or not isinstance(sample[0], dict)):
        return result
    original = sample[0]
    for row in (item, original):
        if any(not _valid_ms(row.get(k)) for k in TIMES):
            return result
        if row["secondMs"] < row["firstMs"]:
            return result
    delta = max(abs(item[k] - original[k]) for k in TIMES)
    offset = item["firstMs"] - item["doneMs"]
    matches = (type(item.get("firstMinusDoneMs")) is int
               and item["firstMinusDoneMs"] == offset and delta <= WAKE_TOLERANCE)
    result.update(delivery="matched" if matches else "mismatch", delta_ms=delta,
                  first_ms=item["firstMs"], second_ms=item["secondMs"],
                  done_ms=item["doneMs"], after_done_ms=offset)
    return result


def rate_evidence(media, enabled):
    """Only accept flags on the exact fourth window, never across connections."""
    result = dict(exposure="missing", complete=0, valid=0, low=0, low_smooth=0,
                  mismatches=0, partial=None)
    if not isinstance(media, list) or not media or not all(isinstance(x, dict) for x in media):
        return result
    if not enabled:
        result["exposure"] = ("unexpected" if any("rate_exposure" in x for x in media) else "off")
        return result
    windows = [dict(x, window=i) for i, x in enumerate(media, 1)]
    result["mismatches"] = sum("rate_exposure" in x for i, x in enumerate(media, 1) if i % 4)
    result["partial"] = len(media) % 4
    for item in blocks(windows):
        if item["evidence"] == "partial":
            continue
        result["complete"] += 1
        expected = dict(block=result["complete"], valid=int(item["evidence"] == "ok"))
        if expected["valid"]:
            result["valid"] += 1
            result["low"] += item["low"]
            result["low_smooth"] += item["low_smooth"] or 0
            for k in ("span_ms", "mean_kbps", "low", "decoded_fps", "freezes", "low_smooth"):
                if item[k] is not None:
                    expected[k] = item[k]
        actual = media[item["last"] - 1].get("rate_exposure")
        if (actual != expected
                or any(type(v) is not type(expected[k]) for k, v in actual.items())):
            result["mismatches"] += 1
    if result["mismatches"]:
        result["exposure"] = "mismatch"
    elif result["valid"]:
        result["exposure"] = "matched"
    return result
