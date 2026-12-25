"""Conservative clock bounds and receive-counter stalls. No payloads or host names."""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass


def _integer(x):
    if not isinstance(x, str) or not x.isascii() or not x.isdecimal() or len(x) > 20:
        raise ValueError("integer")
    return int(x)


def _bound(triples):
    if not isinstance(triples, list) or len(triples) != 7:
        raise ValueError("sample count")
    lower, upper, previous = [], [], 0
    for a, t, b in triples:
        if any(type(v) is not int for v in (a, t, b)) or not previous <= a <= b or t <= 0:
            raise ValueError("clock order")
        lower.append(t - b - 2)
        upper.append(t - a + 2)
        previous = b
    result = max(lower), min(upper)
    if not 0 <= result[1] - result[0] <= 480:
        raise ValueError("clock uncertainty")
    return result


def clock_bounds(start, end):
    """Bracket two independent 7-probe exchanges, allowing 10 ms drift."""
    edges = []
    for stamp in (start, end):
        a, b = _bound(stamp["server"])
        x, y = _bound(stamp["client"])
        if stamp["server"][-1][-1] > stamp["client"][0][0]:
            raise ValueError("clock sequence")
        edges.append((x - b, y - a))
    if start["client"][-1][-1] >= end["server"][0][0]:
        raise ValueError("clock range")
    lo, hi = min(e[0] for e in edges) - 10, max(e[1] for e in edges) + 10
    if hi - lo > 200:
        raise ValueError("clock span")
    return lo, hi


@dataclass(frozen=True)
class Samples:
    index: int
    cpu_ms: int
    times: tuple
    records: tuple


def read_samples(lines):
    it = iter(lines)
    if not (header := next(it, "").strip()).startswith("wlan2,"):
        raise ValueError("format")
    _, index, secs, step = header.split(",")
    index, secs = _integer(index), _integer(secs)
    if step != "40" or not 1 <= index <= 65535 or not 4 <= secs <= 3600:
        raise ValueError("sample header")
    data = []
    for line in it:
        if line.startswith("end,"):
            cpu = _integer(line.strip().split(",", 1)[1])
            break
        rec = tuple(map(_integer, line.strip().split(",")))
        if len(rec) != 8 or len(data) >= secs * 35:
            raise ValueError("sample columns or overflow")
        if data:
            prev = data[-1]
            if any(y < x for x, y in zip(prev, rec)) or rec[1] <= prev[1]:
                raise ValueError("counter reset")
            if abs((rec[0] - rec[1]) - (data[0][0] - data[0][1])) > 25:
                raise ValueError("clock step")
        data.append(rec)
    else:
        raise ValueError("truncated")
    if (any(s.strip() for s in it) or not data or data[0][1] > 400 or
            not secs * 1000 <= data[-1][1] <= secs * 1000 + 400):
        raise ValueError("duration")
    return Samples(index, cpu, tuple(r[0] for r in data), tuple(data))


def _continuous(rows, axis):
    start = peak = 0
    for pos in range(1, len(rows)):
        if rows[pos][axis] != rows[pos-1][axis]:
            start = pos
        peak = max(peak, rows[pos][1] - rows[start][1])
    return peak


def observe(samples, window, offsets, *, index, udp):
    # Server telemetry is timestamped on arrival. Neighbourhood, not attribution.
    lo, hi = offsets
    end = window["time_ms"]
    width = window["window_ms"]
    if (any(type(v) is not int for v in (lo, hi, end, width, index)) or
            not 0 <= hi - lo <= 200 or type(udp) is not bool or not 500 <= width <= 1800):
        raise ValueError("window")
    if index != samples.index:
        raise ValueError("route index")
    left = end - width + lo - 600
    right = end + hi + 100
    i = bisect_right(samples.times, left) - 1
    j = bisect_left(samples.times, right)
    if i < 0 or j >= len(samples.times):
        return {"sample": "outside"}
    rows = samples.records[i:j+1]
    if max(b[1] - a[1] for a, b in zip(rows, rows[1:])) > 80:
        return {"sample": "scheduler"}
    delta = [b - a for a, b in zip(rows[0], rows[-1])]
    if delta[2] < 65536 or (udp and delta[6] < 60):
        return {"sample": "low_activity"}
    return dict(sample="observed", receive_flat_ms=_continuous(rows, 2),
                udp_flat_ms=_continuous(rows, 6) if udp else None,
                rx_kib=delta[2] // 1024, rx_discard=delta[4], rx_errors=delta[5],
                udp_errors=delta[7] if udp else None)
