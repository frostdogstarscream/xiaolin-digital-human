"""PCM16 packet boundaries, resampling and in-memory utterance recovery."""

import asyncio
import audioop
from dataclasses import dataclass
import numpy as np


@dataclass(frozen=True)
class PcmPacer:
    """Real-time 16 kHz PCM16 clock. Only a growing backlog enables catch-up."""

    packet_ms: int = 20
    catch_up_ms: int = 12
    backlog_ms: int = 80

    def __post_init__(self):
        if not (0 < self.catch_up_ms <= self.packet_ms <= self.backlog_ms):
            raise ValueError("Invalid microphone pacing")

    @property
    def size(self):
        return self.packet_ms * 32

    def deadline(self, previous, now, queued_bytes, *, catch_up):
        congested = catch_up and queued_bytes > self.backlog_ms * 32
        step = self.catch_up_ms if congested else self.packet_ms
        # Do not release a burst of late packets in the same loop iteration.
        return max(previous + step / 1000, now)

    def take(self, buffer):
        block = buffer[: self.size]
        del buffer[: self.size]
        return block

    def pad(self, block):
        return block.ljust(self.size, b'\0')


MIC_BYTES = 1280  # 40 ms, 16 kHz mono PCM16


def initial_pcm(raw, trim):
    """24 kHz mono PCM16. Never wait for a second chunk or remove a quiet onset."""
    if len(raw) < 48 or len(raw) % 2:
        return raw, 0, None
    # Limit inspection to 320 ms. Only near-digital silence is eligible.
    x = np.abs(np.frombuffer(raw[: 320 * 48], '<i2').astype(np.int32))
    audible = np.flatnonzero(x > 500)
    if not audible.size:
        return raw, 0, None
    onset = int(audible[0])
    if not trim:
        return raw, 0, round(onset / 24, 2)
    quiet = int(np.argmax(x > 16))
    # Keep >=20 ms before even a -66 dBFS transient. The resampler and
    # the lip model receive exactly the same shortened stream.
    skip = min(160, max(0, (quiet // 240 - 2) * 10))
    return raw[skip * 48 :], skip, round(onset / 24, 2)


def pcm_packets(data):
    for offset in range(0, len(data), MIC_BYTES):
        yield data[offset : offset + MIC_BYTES]


class InputWindow:
    """A bounded, in-memory copy of one utterance. Never log or persist PCM."""

    LIMIT = 12 * 32000

    def __init__(self):
        self.clear()

    def clear(self):
        if getattr(self, '_continued', None) is not None:
            self._continued.set()
        self._continued = None
        self.generation = getattr(self, 'generation', 0) + 1
        self.pcm = bytearray()
        self.voiced = self.quiet = 0
        self.resumed = self.overflow = False
        self.max_pause = 0
        self.last_voice = None

    def feed(self, block, now):
        for i in range(0, len(block), 640):
            part = block[i : i + 640]
            rms = audioop.rms(part, 2)
            if rms >= 328:
                if self.voiced and self.quiet >= 400 * 32:
                    self.resumed = True
                    self.max_pause = max(self.max_pause, self.quiet)
                self.voiced += len(part)
                if self._continued is not None and self.voiced - self._waiting_at >= 40 * 32:
                    self._continued.set()
                self.last_voice = now
                self.quiet = 0
            else:
                self.quiet += len(part)
            if self.overflow:
                continue
            self.pcm.extend(part)
            if not self.voiced:
                del self.pcm[: -200 * 32]
            if len(self.pcm) > self.LIMIT:
                self.pcm.clear()
                self.overflow = True

    async def wait_for_continuation(self, now):
        """Watch only a syntactically unfinished input, never a complete question."""
        remaining = min(.55, 1.38 - (now - self.last_voice)) if self.last_voice is not None else 0
        if remaining <= 0 or self.overflow or self._continued is not None:
            return False
        event = self._continued = asyncio.Event()
        self._waiting_at = self.voiced
        try:
            await asyncio.wait_for(event.wait(), remaining)
            return self._continued is event and not self.overflow
        except asyncio.TimeoutError:
            return False
        finally:
            if self._continued is event:
                self._continued = None

    def premature(self, now, pending):
        return (
            self.voiced >= 160 * 32
            and self.last_voice is not None
            and (pending > 0 or (self.resumed and now - self.last_voice < 0.32))
        )

    def joined(self):
        # Only on recovery. Keep every non-silent frame. Never join an
        # overflowed suffix to an unrelated question, or touch the live path.
        if self.overflow or not self.voiced:
            return b''
        result = bytearray()
        quiet = 0
        for i in range(0, len(self.pcm), 640):
            part = self.pcm[i : i + 640]
            quiet = quiet + len(part) if audioop.rms(part, 2) < 32 else 0
            if quiet <= 200 * 32:
                result.extend(part)
        return bytes(result)


def enqueue_pcm(job, raw, enqueue):
    """Convert a continuous 24 kHz stream, retaining a real final render frame.

    One conversion state belongs to exactly one response. Keeping 1..320
    samples (including exact 20 ms multiples) avoids an empty end marker.
    """
    converted, job['rate_state'] = audioop.ratecv(raw, 2, 1, 24000, 16000, job['rate_state'])
    pending = job['pending'] + converted
    count = max(0, (len(pending) - 1) // 640) * 640
    if count:
        if enqueue(job, pending[:count]) is False:
            return
    job['pending'] = pending[count:]


def finish_pcm(job, enqueue):
    if not job.get('audio_done') and not job.get('cancelled') and job.get('audio_bytes') and job.get('pending'):
        if enqueue(job, job['pending'], end=True) is False:
            return
        job['pending'] = b''
        job['audio_done'] = True


def wake_preroll(pending, replayed):
    """Drop only leading silence. Preserve the overlap following a wake word."""
    if not replayed:
        for i in range(0, len(pending), 640):
            if audioop.rms(pending[i : i + 640], 2) > 160:
                return pending[max(0, i - 3840) :]
    return pending
