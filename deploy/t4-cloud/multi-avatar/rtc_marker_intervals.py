"""Compare intervals for the same two video timestamps. No shared clock is assumed.

Along the test path these are complete TURN marker arrival at the asyncio
reader, release from its queue, local TCP submission, browser receive time and
presentation time. A marker is not proof of a complete decodable access unit.
"""

from collections import defaultdict

from rtc_pressure_summary import validate


MASK = 0xFFFFFF
NAMES = ("arrival", "read", "write", "receive", "present")


def natural(v, maximum=10**10):
    return type(v) is int and 0 <= v <= maximum


def submission_boundary(reader, wire):
    """Require a closed proxy and at most its last 16 KiB between drain and read."""
    read, written, drained = (wire.get(k) for k in ("read", "written", "drained"))
    if (wire.get("closed") is not True or not all(natural(x) for x in (read, written, drained))
            or not 0 < drained <= written <= read == reader["readout"] <= reader["inbound"]
            or read - drained > 16384):
        raise ValueError("Unverified submission boundary")
    return written


def parse(reader, *, wire=None):
    # Historical trials used the read head. A separate schedule records the
    # write head, which may lag the read head at cancellation. Neither can
    # fabricate a submission timestamp for a pending marker.
    boundary = reader["readout"] if wire is None else submission_boundary(reader, wire)
    meter = reader.get("markers") or {}
    if (
        set(meter) != {"version", "overflow", "pending", "rows"}
        or meter["version"] != 1
        or not all(natural(meter[k]) for k in ("version", "overflow", "pending"))
        or meter["overflow"]
        or not isinstance(meter["rows"], list)
        or not 0 < len(meter["rows"]) <= 8192
    ):
        raise ValueError("Missing or overrun marker data")
    streams = defaultdict(lambda: defaultdict(list))
    last_time = 0
    last_read = last_write = last_pause = offset = pending = 0
    by_stream = {}
    for s in meter["rows"]:
        if not isinstance(s, list) or len(s) != 9:
            raise ValueError("Invalid marker row")
        stream, phase, arrival, read, write, pauses, gaps, late, edge = s
        if (
            not natural(stream, 15)
            or not natural(phase, MASK)
            or not all(natural(v) for v in (arrival, pauses, gaps, late, edge))
            or not last_time <= arrival <= 180000000
            or not last_pause <= pauses <= reader["stops"]
            or not offset < edge <= reader["inbound"]
            or gaps > reader["missing"]
        ):
            raise ValueError("Discontinuous ingress")
        prev = by_stream.get(stream, (0, 0))
        if gaps < prev[0] or late < prev[1]:
            raise ValueError("Stream counters moved backward")
        by_stream[stream] = (gaps, late)
        offset, last_time, last_pause = edge, arrival, pauses
        if read is None and write is None:
            pending += 1
            if edge <= boundary:
                raise ValueError("Unsubmitted marker in observed body")
            continue
        if (
            pending
            or not natural(read)
            or not natural(write)
            or not last_write <= write <= 180000000
            or not last_read <= read
            or not arrival <= read <= write
            or edge > boundary
        ):
            raise ValueError("Invalid marker time or boundary")
        last_read, last_write = read, write
        streams[stream][phase].append((arrival, read, write, pauses, gaps, late, edge))
    if pending != meter["pending"]:
        raise ValueError("Unaccounted tail")
    return streams


def match(browser, streams):
    # A retransmission stream may have a subset of the same timestamps.
    phases = {tick for tick in browser if natural(tick, MASK)}
    scores = sorted(
        ((len(phases.intersection(stream)), idx) for idx, stream in streams.items()), reverse=True
    )
    if not scores or scores[0][0] < 100 or (len(scores) > 1 and 2 * scores[1][0] >= scores[0][0]):
        raise ValueError("No unique primary marker stream")
    return streams[scores[0][1]]


def intervals(frames, ticks, stream, *, minimum=100):
    if (
        not isinstance(ticks, list)
        or not minimum <= len(ticks) == len(frames) <= 6000
        or any(not natural(n, MASK) and n is not None for n in ticks)
    ):
        raise ValueError("Unpaired browser data")
    unique = [n for n in ticks if n is not None]
    if len(unique) != len(set(unique)):
        raise ValueError("Repeated browser timestamp")
    rows = []
    prior = None
    matched = 0
    for f, phase in zip(frames, ticks, strict=True):
        if not isinstance(f, list) or len(f) != 5 or not all(natural(f[i], 180000) for i in (0, 1)):
            raise ValueError("Incomplete presented frame")
        marker = stream.get(phase, [])
        hit = marker[0] if len(marker) == 1 and natural(f[2], 180000) else None
        if hit:
            matched += 1
        if prior is not None:
            before, previous, stamp = prior
            steps = f[0] - before[0]
            gap = f[1] - before[1]
            if steps <= 0 or gap < 0:
                raise ValueError("Presentation order")
            row = dict(frame=f[0], steps=steps, present_ms=gap, large=int(gap >= 140))
            if steps != 1:
                row["status"] = "skipped_callback"
            elif hit is None or previous is None:
                row["status"] = "missing"
            elif ((phase - stamp) & MASK) != 1800:
                row["status"] = "source_jump"
            elif hit[6] <= previous[6] or f[2] < before[2]:
                row["status"] = "reordered"
            else:
                points = [round((hit[i] - previous[i]) / 1000, 3) for i in range(3)] + [f[2] - before[2], gap]
                row.update({name + "_ms": v for name, v in zip(NAMES, points)})
                for i, k in enumerate(("queue", "shaping", "post_write", "post_receive")):
                    row[k + "_delta_ms"] = round(points[i + 1] - points[i], 3)
                row.update(
                    status="measured",
                    pauses=hit[3] - previous[3],
                    sequence_gaps=hit[4] - previous[4],
                    late=hit[5] - previous[5],
                    queue_tail_ms=round((hit[1] - hit[0]) / 1000, 3),
                    shape_tail_ms=round((hit[2] - hit[1]) / 1000, 3),
                )
                # Differences, not absolute cross-host latency or an assignment of blame.
                if row["sequence_gaps"] or row["late"]:
                    row["status"] = "sequence_change"
            rows.append(row)
        prior = f, hit, phase
    return matched, rows


def observe(attempt, active, *, check_written=False):
    result = attempt.get("result") or {}
    reports = attempt.get("marker_reader")
    if (
        not isinstance(reports, list)
        or len(reports) != 1
        or len(attempt.get("wires", [])) != 1
        or len(attempt.get("streams", [])) != 1
    ):
        raise ValueError("Missing or multiple flows")
    report = reports[0]
    totals, _ = validate(report, attempt["wires"][0], attempt["streams"][0], 65536)
    wire = attempt["wires"][0] if check_written else None
    if check_written:
        totals["read_not_written"] = report["readout"] - submission_boundary(report, wire)
    if not active:
        if "markers" in report or result.get("markerTicks") is not None:
            raise ValueError("Unexpected marker probe")
        return dict(status="absent", **totals), []
    frames = result.get("frameTrace")
    ticks = result.get("markerTicks")
    if not isinstance(ticks, list) or not isinstance(frames, list) or result.get("frameOverflow") != 0:
        raise ValueError("Invalid callback evidence")
    stream = match(ticks, parse(report, wire=wire))
    if check_written:
        totals["waiting_in_chunk"] = sum(
            r[4] is None and r[8] <= report["readout"] for r in report["markers"]["rows"]
        )
    n, rows = intervals(frames, ticks, stream)
    coverage = n / len(ticks)
    status = "measured" if n >= 100 and coverage >= 0.95 else "low_coverage"
    return (
        dict(
            status=status,
            frames=len(ticks),
            matched=n,
            coverage=round(coverage, 6),
            pending=report["markers"]["pending"],
            **totals,
        ),
        rows,
    )
