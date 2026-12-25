"""Replay synthetic NACKs against the installed aiortc, entirely in memory."""
import asyncio
import gc
from hashlib import sha256
import json
from unittest.mock import patch
import weakref

from aiortc import rtcrtpsender as rtc
from aiortc.rtp import RtpPacket

from rtc_transport import VideoPacer
from test_repair_burst import receiver, request


def create_peer(mode, count):
    pc, tx, seq, emitted = receiver("", count)
    if mode:
        pc.video_pacer.detach(pc)
        VideoPacer.install(pc, tx, coalesce=True, smooth=True, fine=True,
                           slice_tcp=True, repair_refs=mode)
    now = [1.]
    pc.video_pacer.clock = lambda: now[0]
    pc.video_pacer.observe_path(dict(route_id=3))
    return pc, tx, seq, emitted, now


def track(history):
    return [weakref.ref(p) for p in history.values()]


def measure(refs):
    gc.collect()
    living = [r() for r in refs if r() is not None]
    return len(living), sum(len(p.payload) for p in living)


async def trial(mode, size):
    pc, tx, seq, emitted, now = create_peer(mode, size)
    pacer = pc.video_pacer
    history = tx._RTCRtpSender__rtp_history
    refs = track(history)
    await request(tx, seq)
    await request(tx, seq)
    first = pacer.snapshot()
    if not (len(emitted) == size and first["nack_coalesced"] == size):
        raise ValueError("First repair or immediate repeat changed")
    # Entirely replace the sender's history. Retain the peer and the hook.
    for s in seq:
        new = (s+size) % 65536
        history[s % size] = RtpPacket(
            payload_type=101, sequence_number=new, timestamp=240,
            ssrc=44, payload=new.to_bytes(2, "big")+b"y"*1198)
    alive, payload = measure(refs)
    stale = pacer.snapshot()
    await request(tx, seq)
    # A wrapped sequence number is a new identity even on the same clock tick.
    for s in seq:
        history[s % size] = RtpPacket(
            payload_type=101, sequence_number=s, timestamp=360,
            ssrc=44, payload=s.to_bytes(2, "big")+b"z"*1198)
    await request(tx, seq)
    now[0] += .09
    await request(tx, seq)
    finish = pacer.snapshot()
    pacer.detach(pc)
    if not (len(emitted) == 3*size and finish["history_misses"] == size
            and not finish["nack_coalesced"] and measure(refs) == (0, 0)):
        raise ValueError("Mismatch after history replacement")
    row = dict(mode=mode or "base", slots=size, retained=alive, retained_payload=payload,
               repairs=len(emitted), missed=finish["history_misses"],
               coalesced=first["nack_coalesced"], wire_bytes=sum(map(len, emitted)),
               sha256=sha256(b"".join(emitted)).hexdigest())
    row.update((k, v) for k, v in stale.items() if k.startswith("rtx_ref_"))
    return row


async def replay(modes=("", "strong", "weak", "weak", "strong")):
    rows = []
    for size in (128, 512, 1024):
        # This process has no real connections. Match the historical ring sizes.
        with patch.object(rtc, "RTP_HISTORY_SIZE", size):
            part = [await trial(mode, size) for mode in modes]
            if len({r["sha256"] for r in part}) != 1:
                raise ValueError("Wire mismatch")
            for r in part:
                expected = 0 if r["mode"] == "weak" else size
                if (r["retained"], r["retained_payload"]) != (expected, 1200*expected):
                    raise ValueError("Unexpected retained references")
            rows.extend(part)
    return rows



async def cost(mode, turns=12):
    """Warm a full history, then request each sequence once per 90 ms clock step."""
    from time import perf_counter_ns
    pc, tx, seq, data, clock = create_peer(mode, 1024)
    p = pc.video_pacer
    await request(tx, seq)
    p.snapshot()
    data.clear()
    start = perf_counter_ns()
    for _ in range(turns):
        clock[0] += .09
        await request(tx, seq)
    done = perf_counter_ns()
    timing = []
    for _ in range(100):
        tick = perf_counter_ns()
        p.snapshot()
        timing.append(perf_counter_ns()-tick)
    p.detach(pc)
    if len(data) != turns*len(seq):
        raise ValueError("Unexpected repair throughput")
    return dict(mode=mode, repairs=len(data), ns_per_repair=round((done-start)/len(data)),
                median_snapshot_ns=sorted(timing)[49], sha256=sha256(b"".join(data)).hexdigest())


async def benchmark():
    results = []
    with patch.object(rtc, "RTP_HISTORY_SIZE", 1024):
        for mode in ("strong", "weak", "weak", "strong")*3:
            results.append(await cost(mode))
    if len({r["sha256"] for r in results}) != 1:
        raise ValueError("Benchmark produced different bytes")
    return results


if __name__ == "__main__":
    print(json.dumps(dict(lifetime=asyncio.run(replay()), cost=asyncio.run(benchmark()))))
