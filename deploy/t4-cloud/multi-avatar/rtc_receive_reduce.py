"""Reduce a calibrated group of previously admitted RTC attempts. No raw output."""
from rtc_receive_counters import clock_bounds
from rtc_receive_segments import observe_one
from rtc_receive_summary import summary


def _is_udp(result):
    route = result.get("route")
    relay = (result.get("routeSample") or {}).get("relay")
    if route in ("prflx", "srflx", "host") and not relay:
        return True
    if route == "relay" and relay in ("udp", "tcp"):
        return relay == "udp"
    raise ValueError("route")


def reduce_batch(samples, start, end, attempts, *, index):
    """Use complete clock brackets and windows. Never infer a missing route.

    Pass the complete group after checking the separate media audit. A route
    before and after each attempt is required. Missing data is not a zero.
    """
    if not samples or not attempts:
        raise ValueError("empty batch")
    offsets = clock_bounds(start, end)
    first, last = start["server"][-1][1], end["server"][0][1]
    if first >= last:
        raise ValueError("clock boundaries")
    totals = dict(attempts=len(attempts), segments=len(samples),
                  readings=sum(len(s.times) for s in samples),
                  duration_ms=sum(s.records[-1][1] for s in samples),
                  cpu_ms=sum(s.cpu_ms for s in samples),
                  uncertainty_ms=offsets[1]-offsets[0],
                  outside_bracket=0, short_or_long=0, missing_count=0)
    windows = []
    for slot, attempt in enumerate(attempts):
        if attempt.get("route") != [index, index] or attempt.get("returncode") != 0:
            raise ValueError("invalid attempt")
        udp = _is_udp(attempt.get("result") or {})
        media = (attempt.get("stats") or {}).get("media")
        if not media:
            raise ValueError("missing media")
        for pos, row in enumerate(media):
            width, stamp = row.get("window_ms"), row.get("time_ms")
            if type(width) is not int or type(stamp) is not int:
                raise ValueError("invalid window")
            if not 500 <= width <= 1800:
                totals["short_or_long"] += 1
                continue
            if not first <= stamp <= last:
                totals["outside_bracket"] += 1
                continue
            if row.get("freezeCount") is None:
                totals["missing_count"] += 1
                continue
            values = observe_one(samples, row, offsets, index=index, udp=udp)
            windows.append(dict(slot=slot, index=pos, udp=int(udp), freezes=row["freezeCount"],
                                tx_gap=row.get("send_gap_ms"), rx_gap=row.get("receive_gap_ms"),
                                present_gap=row.get("present_gap_ms"), **values))
    if not windows:
        raise ValueError("no eligible windows")
    return totals, summary(windows)
