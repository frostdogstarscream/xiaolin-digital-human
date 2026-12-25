"""Byte-only queue control for B4.12. No network endpoint arguments or media."""
import asyncio
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import socket
import sys
from time import perf_counter

from rtc_trial_link import serve_link, wait_until
from rtc_trial_pressure import LIMITS, PressureConnector

HERE = "127.0.0.1"
TABLE = "46a290198cd1681b71af6f11fc8acacb11054535e13964b037a474b5278e1fc8"
COLUMNS = ("due_us", "send_us", "drained_us", "delivered_us", "bytes")
PROFILE_ORDER = (("A", "rate_only"), ("B", "weak"), ("B", "rate_only"), ("A", "weak"))


def sizes(path):
    value = path.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(value).hexdigest() != TABLE:
        raise ValueError("Use the fixed B4.15 p4main68 paired table")
    rows = list(csv.DictReader(io.StringIO(value.decode("utf8"))))
    return {arm: [int(r["bytes"])-4*int(r["nals"]) for r in rows if r["arm"] == arm]*2
            for arm in ("A", "B")}


def payloads(lengths):
    # Mock ChannelData headers and opaque padding only. Preserve frame sizes,
    # not encoded slices, actual RTP packetization or browser decoding costs.
    frames = []
    sequence = 65500
    for i, n in enumerate(lengths):
        if type(n) is not int or not 0 < n <= 65536 or i >= 312:
            raise ValueError("Invalid frame length")
        frame = bytearray()
        for offset in range(0, n, 1152):
            length = min(1152, n-offset)
            frame.extend(b"\x40\x01" + (12+length).to_bytes(2,"big"))
            frame.extend(b"\x80\x61" + sequence.to_bytes(2,"big"))
            frame.extend((i*1800).to_bytes(4,"big") + b"TEST")
            frame.extend(bytes((length+3)//4*4))
            sequence = (sequence+1) % 65536
        frames.append(bytes(frame))
    if not frames:
        raise ValueError("No frames")
    return frames


async def trial(lengths, profile, limit):
    frames = payloads(lengths)
    if profile not in {"weak","rate_only"}:
        raise ValueError("Expected the calibrated profiles")
    connector = PressureConnector()
    connector.select(limit)
    done = asyncio.get_running_loop().create_future()
    start = None
    samples = [[i*20000, None, None, None, len(x)] for i, x in enumerate(frames)]
    def stamp():
        return round((perf_counter()-start)*1e6)

    async def origin(reader, writer):
        nonlocal start
        try:
            if await reader.readexactly(1) != b"R" or start is not None:
                raise ValueError("Expected one receiver")
            start = perf_counter()
            for sample, packet in zip(samples,frames):
                await wait_until(start + sample[0]/1e6, perf_counter())
                sample[1] = stamp()
                writer.write(packet)
                await writer.drain()
                sample[2] = stamp()
            done.set_result(True)
        except Exception as exc:
            if not done.done():
                done.set_exception(exc)
        finally:
            writer.close()

    async with await asyncio.start_server(origin, HERE, 0) as src:
        ready, flows = asyncio.Event(), []
        with socket.socket() as sock:
            sock.bind((HERE, 0))
            port = sock.getsockname()[1]
        link = asyncio.create_task(serve_link(
            HERE, src.sockets[0].getsockname()[1], port, ready, flows,
            profile=profile, calibrated=True, measure=True, connector=connector))
        try:
            await asyncio.wait_for(ready.wait(), 2)
            reader, writer = await asyncio.open_connection(HERE,port)
            try:
                writer.write(b"R")
                await writer.drain()
                for sample, packet in zip(samples,frames):
                    block = await reader.readexactly(len(packet))
                    sample[3] = stamp()
                    if block != packet:
                        raise ValueError("Unexpected bytes")
                if await reader.read(1):
                    raise ValueError("Trailing bytes")
                await done
            finally:
                writer.close()
                await writer.wait_closed()
        finally:
            link.cancel()
            await asyncio.gather(link, return_exceptions=True)
            if done.done():
                done.exception()
    [flow] = flows
    stats = flow.wire.snapshot(flow.pauses)
    for key in ("points", "port"):
        stats.pop(key)
    pressure = dict(flow.pressure)
    pressure.pop("points")
    return dict(samples=samples, pressure=pressure, wire=stats)


def summary(result, lengths, profile, limit):
    frames = payloads(lengths)
    samples, p, w = (result[k] for k in ("samples","pressure","wire"))
    total = sum(map(len,frames))
    if (len(samples) != len(frames) or p["limit"] != limit or
            w["profile"] != profile or not w["shaped"] or w["timer"] != "credit16-v1"
            or not w["closed"] or w["stop_reason"] != "downlink_eof"
            or any(p[k] for k in ("pending","invalid","overflow","missing"))
            or {total,p["inbound"],p["readout"],w["read"],w["written"],w["drained"]} != {total}):
        raise ValueError("Incomplete control flow")
    previous = 0
    for i,(sample,frame) in enumerate(zip(samples,frames)):
        due,sent,drained,delivered,n = sample
        if (not all(type(v) is int for v in sample) or due != i*20000 or n != len(frame)
                or sent < due or drained < sent or delivered < max(previous,sent)):
            raise ValueError("Invalid timing or byte count")
        previous = delivered
    def percentile(data, fraction):
        return round(sorted(data)[math.ceil(len(samples)*fraction)-1]/1000, 2)
    delays = [item[3]-item[1] for item in samples]
    return dict(frames=len(frames), wire_bytes=total, reader_high=p["high"], stops=p["stops"],
                stopped_ms=p["stopped_ms"], longest_stop_ms=p["longest_ms"], missing=p["missing"],
                stalls=w["pauses"], elapsed_ms=w["elapsed_ms"],
                send_slip_p95_ms=percentile([s[1]-s[0] for s in samples], .95),
                drain_peak_ms=percentile([s[2]-s[1] for s in samples], 1),
                transit_p50_ms=percentile(delays, .50), transit_p95_ms=percentile(delays, .95),
                scheduled_p95_ms=percentile([s[3]-s[0] for s in samples], .95),
                transit_peak_ms=percentile(delays, 1), end_lag_ms=round((previous-samples[-1][0])/1000, 2))


async def collect(path):
    fixtures = sizes(path)
    data = []
    for arm,profile in PROFILE_ORDER:
        for limit in (LIMITS[0], LIMITS[1], LIMITS[1], LIMITS[0]):
            result = await asyncio.wait_for(trial(fixtures[arm],profile,limit), 30)
            summary(result, fixtures[arm],profile,limit)
            data.append(result)
    return dict(python=sys.version.split()[0], fixture=TABLE, columns=COLUMNS, trials=data)


def export(data, paired, dest):
    fixtures = sizes(paired)
    if data["fixture"] != TABLE or tuple(data["columns"]) != COLUMNS or len(data["trials"]) != 16:
        raise ValueError("Unexpected controls")
    rows, points = [], []
    for i,result in enumerate(data["trials"]):
        arm,profile = PROFILE_ORDER[i//4]
        limit = LIMITS[int(i%4 in (1,2))]
        slot = "C%02d" % (i+1)
        rows.append(dict(slot=slot, source=arm, profile=profile, limit=limit,
                         **summary(result,fixtures[arm],profile,limit)))
        points.extend(dict(slot=slot, **dict(zip(COLUMNS, s))) for s in result["samples"])
    dest.mkdir(exist_ok=False)
    for name, table in (("totals.csv",rows), ("timeline.csv",points)):
        with (dest/name).open("x",encoding="utf8",newline="") as f:
            writer = csv.DictWriter(f,fieldnames=list(table[0]),lineterminator="\n")
            writer.writeheader()
            writer.writerows(table)
    return rows


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("rtc_reader_control.py <B4.15 paired.csv>")
    print(json.dumps(asyncio.run(collect(Path(sys.argv[1]))),separators=(",",":")))
