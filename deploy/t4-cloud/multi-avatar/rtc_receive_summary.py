"""Aggregate diagnostic counter windows without exposing host measurements."""
from collections import Counter, defaultdict


STATUSES = ("observed", "outside", "scheduler", "low_activity")


def summary(windows):
    """Only accept derived observations. Never return timestamps or addresses.

    Classify each window at most once. The presence of two long flat
    intervals in one neighbourhood does not imply that they overlap.
    """
    grouped = defaultdict(Counter)
    seen = set()
    for window in windows:
        key = window["slot"], window["index"]
        if key in seen:
            raise ValueError("duplicate window")
        seen.add(key)
        status = window["sample"]
        route = window["udp"]
        if status not in STATUSES or type(route) is not int or route not in (0, 1):
            raise ValueError("unknown sample or route")
        freezes = window.get("freezes")
        if freezes is not None and (type(freezes) is not int or freezes < 0):
            raise ValueError("invalid freeze count")
        protocol = "udp" if route else "tcp"
        group = grouped[protocol, int(bool(freezes))]
        group[status] += 1
        if status != "observed":
            continue
        receive = window["receive_flat_ms"]
        udp = window["udp_flat_ms"]
        if (type(receive) is not int or receive < 0 or
                (route and (type(udp) is not int or udp < 0)) or
                (not route and udp is not None)):
            raise ValueError("counter gap")
        if receive >= 120:
            group["both" if route and udp >= 120 else "nic_only"] += 1
        elif route and udp >= 120:
            group["udp_only"] += 1
        else:
            group["neither"] += 1
        for name in ("tx_gap", "rx_gap", "present_gap"):
            value = window.get(name)
            if value is not None:
                group[name + "_available"] += 1
                group[name + "_120"] += int(value >= 120)
        group["receive_peak"] = max(group["receive_peak"], receive)
        if route:
            group["udp_peak"] = max(group["udp_peak"], udp)
        group["errors"] += int(bool(window.get("rx_errors") or window.get("rx_discard")
                                    or (route and window.get("udp_errors"))))
    rows = []
    for (protocol, frozen), group in sorted(grouped.items()):
        row = dict(protocol=protocol, frozen=frozen)
        for field in (*STATUSES, "both", "udp_only", "nic_only", "neither", "errors",
                      "tx_gap_available", "tx_gap_120", "rx_gap_available", "rx_gap_120",
                      "present_gap_available", "present_gap_120", "receive_peak", "udp_peak"):
            value = group[field]
            if protocol == "tcp" and field in ("both", "udp_only", "udp_peak"):
                value = None
            if not group["observed"] and field not in STATUSES:
                value = None
            row[field] = value
        rows.append(row)
    return rows
