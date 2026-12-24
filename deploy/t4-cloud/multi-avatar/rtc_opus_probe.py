"""Replay one existing 16 kHz mono PCM clip. Emit counters and hashes, no audio."""
import gc
import hashlib
import json
import platform
import statistics
import struct
import time
import tracemalloc
from fractions import Fraction
from pathlib import Path

import aiortc
import av
from aiortc.codecs.opus import OpusDecoder, OpusEncoder
from aiortc.jitterbuffer import JitterFrame
from rtc_opus_compat import install

FIXTURE = "e225caad1e191c604f15eeee6508c549d7dcf116ee9466e8859c1fbb7c624fba"


def stream(pcm, samples=320):
    encoder = OpusEncoder()
    base = Fraction(1, 16000)
    size = samples * 2
    chunks = [pcm[i:i+size] for i in range(0, len(pcm)-size+1, size)]

    def ask(index):
        frame = av.AudioFrame(format="s16", layout="mono", samples=samples)
        frame.planes[0].update(chunks[index % len(chunks)])
        frame.sample_rate = 16000
        frame.pts = index * samples
        frame.time_base = base
        return encoder.encode(frame)
    return ask


def packet_check(pcm, samples, count):
    ask = stream(pcm, samples)
    decoder = OpusDecoder()
    encoded, clock, decoded = [hashlib.sha256() for _ in range(3)]
    packets = frames = volume = 0
    for i in range(count):
        payloads, pts = ask(i)
        clock.update(struct.pack(">Iq", len(payloads), -1 if pts is None else pts))
        for index, data in enumerate(payloads):
            target = pts + 960 * index
            if target != 960 * packets:
                raise ValueError("Opus timestamp gap")
            encoded.update(struct.pack(">I", len(data)))
            encoded.update(data)
            packets += 1
            volume += len(data)
            for frame in decoder.decode(JitterFrame(data=data, timestamp=target)):
                if not (frame.pts == 960 * frames and frame.sample_rate == 48000
                        and frame.samples == 960 and frame.layout.name == "stereo"
                        and frame.format.name == "s16"):
                    raise ValueError("Invalid decoded frame or clock")
                decoded.update(bytes(frame.planes[0])[:frame.samples * 4])
                frames += 1
    if frames != packets or not 0 <= samples * count - frames * 320 <= 320:
        raise ValueError("Incorrect Opus duration")
    return dict(samples=samples, count=count, packets=packets, decoded=frames, volume=volume,
                payload_sha=encoded.hexdigest(), timing_sha=clock.hexdigest(),
                decoded_sha=decoded.hexdigest())


def measure(pcm, guard, *, steps=60000, timing=18000):
    if hashlib.sha256(pcm).hexdigest() != FIXTURE or tracemalloc.is_tracing():
        raise ValueError("Unexpected fixture or tracer")
    enabled = guard and install(av, aiortc, validation=True)
    versions = dict(av=av.__version__, aiortc=aiortc.__version__, system=platform.system(),
                    python=platform.python_version(), guard=enabled)
    if not enabled and guard:
        return dict(**versions, error="incompatible")
    checks = [packet_check(pcm, size, count) for size, count
              in ((160, 1400), (320, 4800), (640, 350), (320, 4800))]
    if checks[1] != checks[3]:
        raise ValueError("Inconsistent fresh Opus stream")
    ask = stream(pcm)
    for i in range(1000):
        ask(i)
    gc.collect()
    durations = []
    started = time.process_time_ns()
    for i in range(1000, timing + 1000):
        t = time.perf_counter_ns()
        ask(i)
        durations.append(time.perf_counter_ns() - t)
    cpu = (time.process_time_ns() - started) / timing
    durations.sort()
    start = 1000 + timing
    gc.collect()
    tracemalloc.start(1)
    try:
        for i in range(start, start + steps):
            ask(i)
        gc.collect()
        snap = tracemalloc.take_snapshot()
    finally:
        tracemalloc.stop()
    sites = [(item.traceback[0].lineno, item.size, item.count)
             for item in snap.statistics("lineno")
             if Path(item.traceback[0].filename).name == "opus.py"]
    return dict(**versions, checks=checks, steps=steps, timing=timing, opus=sites,
                active_bytes=sum(item[1] for item in sites),
                cpu_us=round(cpu / 1000, 3), median_us=round(statistics.median(durations) / 1000, 3),
                p95_us=round(durations[(95*timing-1)//100] / 1000, 3),
                max_us=round(durations[-1] / 1000, 3))


def execute(path, guard):
    print("OPUS_RESULT " + json.dumps(measure(Path(path).read_bytes(), guard)))


if __name__ == "__main__":
    import sys
    if sys.argv[2:] not in (["original"], ["guard"]):
        raise SystemExit("Expected a fixture path and original or guard")
    execute(sys.argv[1], sys.argv[2] == "guard")
